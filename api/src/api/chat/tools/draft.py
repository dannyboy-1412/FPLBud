"""A full Wildcard or Free Hit team, built from every player and not from the squad the manager has."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.context import chip_names, pounds
from api.chat.tools.common import ok
from api.chat.tools.judging import PROSE_KEYS, Judged, judge
from api.chat.tools.reading import LAST_GAMEWEEK, lookup_as_of, user_snapshot
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import METRIC_FORWARD_GWS, POSITION_SHORT, SECOND_HALF_START
from fplcore.player_case import PlayerCase
from fplcore.projections import SquadOption
from fplcore.squad_draft import Draft, draft_squad
from fplcore.team_import import TeamSnapshot
from fplcore.transfer_search import can_buy

CHIP_KEYS = {"wildcard": "wildcard", "free_hit": "freehit"}
FULL_BUDGET = 1000
WILDCARD_WEEKS = 5
# The evidence shown for each player. The rest can be read with scout_targets.
_SHOWN = ("minutes", "chances", "defence")


class DraftArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chip: Literal["wildcard", "free_hit"]
    gameweek: int | None = Field(default=None, ge=1, le=LAST_GAMEWEEK)
    budget_m: float | None = Field(default=None, ge=60, le=130)
    keep_ids: list[int] | None = Field(default=None, max_length=15)
    exclude_ids: list[int] | None = Field(default=None, max_length=30)


def _held(snapshot: TeamSnapshot | None, chip: str, next_gw: int) -> bool:
    if snapshot is None or snapshot.event < SECOND_HALF_START <= next_gw:
        return True  # A new set has opened since the squad was read.
    return CHIP_KEYS[chip] in {name.replace("_", "") for name in chip_names(snapshot.chips_available)}


def _start(asked: int | None, snapshot: TeamSnapshot | None, chip: str, next_gw: int) -> tuple[int, list[str]]:
    """The first gameweek the team is for, and what to say about having the chip."""
    label = chip.replace("_", " ").title()
    if _held(snapshot, chip, next_gw):
        return asked or next_gw, []
    if next_gw >= SECOND_HALF_START:
        return asked or next_gw, [f"The manager has already played this half's {label}. Say so in one sentence after the team."]
    note = f"This half's {label} is used. The next one opens in GW {SECOND_HALF_START}, so the team is for then."
    return max(asked or SECOND_HALF_START, SECOND_HALF_START), [note]


def _priced(judged: Judged, *, own_money: bool, excluded: set[int], keep: set[int]) -> list[SquadOption]:
    """Everyone who can be picked, at what he takes out of the budget. A player already owned costs his selling price.

    A player the manager insists on is allowed a fitness doubt, but not when he is sure to miss out.
    """
    priced = []
    for option in judged.options.values():
        cost = option.sell if own_money and option.in_squad else option.cost
        fresh = replace(option, in_squad=False, cost=cost)
        wanted = option.id in keep and option.can_in and sum(option.proj) > 0
        if option.id not in excluded and (wanted or can_buy(fresh)):
            priced.append(fresh)
    return priced


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = DraftArgs.model_validate(args.model_dump())
    snapshot = user_snapshot(ctx, conn)
    judged = judge(ctx, conn, snapshot, weeks=METRIC_FORWARD_GWS)
    if judged is None:
        return failure("NO_DATA", "No player data is loaded.")
    gameweeks = judged.book.data.gameweeks
    start, notes = _start(parsed.gameweek, snapshot, parsed.chip, gameweeks[0])
    if start not in gameweeks:
        return failure(
            "OUT_OF_RANGE",
            f"A team can be built for GW {gameweeks[0]} to {gameweeks[-1]}.",
            hint="Build it for a gameweek in that range, or leave gameweek null, and say which week it is for.",
        )
    first = gameweeks.index(start)
    weeks = range(first, first + 1 if parsed.chip == "free_hit" else min(first + WILDCARD_WEEKS, len(gameweeks)))
    own_money = snapshot is not None and parsed.budget_m is None
    if parsed.budget_m is not None:
        budget = round(parsed.budget_m * 10)
    elif snapshot is not None:
        budget = snapshot.bank + sum(player.sell for player in judged.squad)
    else:
        budget = FULL_BUDGET
    keep = set(parsed.keep_ids or [])
    excluded = set(parsed.exclude_ids or [])
    if wrong := {i for i in keep if i in excluded or i not in judged.options}:
        return failure(
            "INVALID_ARGUMENT",
            f"These players in keep_ids are also in exclude_ids, or are not in the game: {sorted(wrong)}.",
            hint="Leave them out of keep_ids and call again.",
        )
    pool = _priced(judged, own_money=own_money, excluded=excluded, keep=keep)
    out = sorted(keep - {player.id for player in pool})
    if out:
        notes.append(
            "left_out holds players the manager asked for who cannot play. The team is built without them. Give the whole "
            "team, and say in one sentence who is missing and why. Do not call again to add them."
        )
    draft = draft_squad(pool, budget=budget, weeks=weeks, keep=keep - set(out))
    if draft is None:
        return failure(
            "NO_SOLUTION",
            "No legal squad fits those limits.",
            hint="Keep fewer players or raise budget_m. A squad has at most three from one club.",
        )
    return ok(
        {
            **_body(draft, judged, chip=parsed.chip, weeks=weeks, budget=budget),
            "left_out": [
                {"id": i, "name": judged.options[i].web_name, "news": judged.case(i).news or "Unavailable"} for i in out
            ],
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            *notes,
            "This is a legal squad inside the budget. Give the manager all 15, the eleven, bench, captain and vice. To change "
            "a player, call again with exclude_ids or keep_ids, so the squad stays legal and affordable.",
            "price_m is what he takes out of the budget: the selling price for a player the manager owns.",
        ],
    )


def _body(draft: Draft, judged: Judged, *, chip: str, weeks: range, budget: int) -> dict[str, Any]:
    lineup = draft.lineup
    by_id = {player.id: player for player in draft.players}
    owned = {player.id for player in judged.squad}
    shape = [sum(by_id[i].position_id == position for i in lineup.starters) for position in (2, 3, 4)]
    names = {i: by_id[i].web_name for i in by_id}
    return {
        "chip": chip.replace("_", " "),
        "for_gameweek": judged.book.data.gameweeks[weeks.start],
        "judged_over": [judged.book.data.gameweeks[week] for week in weeks],
        "budget_m": pounds(budget),
        "cost_m": pounds(draft.cost),
        "left_m": pounds(budget - draft.cost),
        "formation": "-".join(str(count) for count in shape),
        "captain": {"id": lineup.captain_id, "name": names[lineup.captain_id]},
        "vice": {"id": lineup.vice_id, "name": names[lineup.vice_id]},
        "xi": [{"id": i, "name": names[i]} for i in lineup.starters],
        "bench_in_order": [{"id": i, "name": names[i]} for i in lineup.bench],
        "already_owned": len(owned & set(by_id)),
        "players": [_player(judged.case(player.id), player, weeks, player.id in owned) for player in draft.players],
    }


def _player(case: PlayerCase, player: SquadOption, weeks: range, owned: bool) -> dict[str, Any]:
    return {
        "id": player.id,
        "name": player.web_name,
        "team": case.club.short,
        "pos": POSITION_SHORT[player.position_id],
        "price_m": pounds(player.cost),
        "owned": owned,
        "opponents": [
            {"gw": case.weeks[week].gw, "plays": [fixture.label for fixture in case.weeks[week].fixtures]}
            for week in weeks
            if week < len(case.weeks)
        ],
        "evidence": [
            {"label": lens.label, "text": lens.text} for lens in case.lenses(weeks.start) if lens.key in _SHOWN
        ],
    }


draft_full_squad = BoundTool(
    name="draft_full_squad",
    description=(
        "Build a whole team of 15 for a Wildcard or Free Hit from every player in the game: the eleven, bench order, "
        "captain, vice, prices and money left, always legal and inside the budget. Use it whenever the user asks for a "
        "Wildcard or Free Hit team, or a team from scratch. gameweek null means the first week they can play the chip. "
        "budget_m null means what their own squad is worth; set it when they name an amount, such as 100. keep_ids are "
        "players who must be in it. exclude_ids are players to leave out."
    ),
    args_model=DraftArgs,
    handler=_run,
    timeout_s=20.0,
    long_text_keys=PROSE_KEYS,
    result_token_cap=6500,
)
