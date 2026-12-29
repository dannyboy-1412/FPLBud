"""The squad the manager had in an earlier gameweek, and how it differs from the one they have now.

FPL keeps every published squad. It is read when asked for, and the entry id comes from the session, never
from the model. The past squad is history: transfers can only be made from the current one, so the answer
always carries the difference between the two.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from api.chat.tools.common import ok
from api.chat.tools.fpl_feed import FEED_FAULTS, TOOL_TIMEOUT_S, ask_fpl
from api.chat.tools.reading import LAST_GAMEWEEK, no_team, user_snapshot
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.client import FplClient, FplNotFoundError
from fplcore.constants import POSITION_SHORT
from fplcore.current_team import CURRENT_TEAM_KEY
from fplcore.db import chat_repo
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import player_round_points, season_gameweeks
from fplcore.gameweeks import pick_started_gameweek
from fplcore.models import Pick, PicksPayload
from fplcore.team_import import CHIP_CANONICAL, TeamSnapshot

logger = logging.getLogger("fplbud.chat")

# Room for one retry when a request times out.
PICKS_LIMIT_S = 10.0
_STARTERS = 11
_FREE_HIT = "freehit"
_CHIP_LABEL = {"wildcard": "Wildcard", _FREE_HIT: "Free Hit", "bboost": "Bench Boost", "3xc": "Triple Captain"}


class PastSquadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gameweek: int = Field(ge=1, le=LAST_GAMEWEEK)


@dataclass(frozen=True)
class SquadNow:
    """The squad the next deadline starts from."""

    gameweek: int
    player_ids: list[int]
    # Set when the saved squad is a Free Hit team, which has already gone back to the squad before it.
    after_free_hit: int | None = None
    # False when the manager sent the lineup they have for the next deadline.
    published: bool = True


def _chip(name: str | None) -> str | None:
    return CHIP_CANONICAL.get(name.lower(), name.lower()) if name else None


def _free_hit_week(saved: TeamSnapshot) -> int | None:
    """The gameweek of the saved squad when it was only a Free Hit team. A lineup for the next deadline is not."""
    if _sent_lineup(saved) or _chip(saved.active_chip) != _FREE_HIT or saved.event <= 1:
        return None
    return saved.event


def _sent_lineup(saved: TeamSnapshot) -> dict[str, Any] | None:
    return (saved.overrides or {}).get(CURRENT_TEAM_KEY)


def _saved_squad(saved: TeamSnapshot) -> SquadNow:
    sent = _sent_lineup(saved)
    gameweek = int(sent["for_event"]) if sent else saved.event
    return SquadNow(gameweek, [int(pick["element"]) for pick in saved.picks], published=sent is None)


async def _read(client: FplClient, entry_id: int, gameweeks: list[int]) -> list[PicksPayload]:
    return list(await asyncio.gather(*(client.entry_picks(entry_id, gameweek) for gameweek in gameweeks)))


def _players(conn: Any, season: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        """
        select p.id, p.web_name, p.position_id, t.short_name as team_short
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.id = any(%s)
        """,
        [season, ids],
    ).fetchall()
    return {
        int(row["id"]): {
            "id": int(row["id"]),
            "name": str(row["web_name"]),
            "team": str(row["team_short"]),
            "position": POSITION_SHORT.get(int(row["position_id"]), "?"),
        }
        for row in rows
    }


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del conn
    asked = PastSquadArgs.model_validate(args.model_dump()).gameweek
    with ctx.open_conn() as db:
        saved = user_snapshot(ctx, db)
        profile = chat_repo.profile_for_chat(db, ctx.user_id) if saved is not None else None
        season = ctx.season_id or current_season_id(db)
        gameweeks = season_gameweeks(db, season)
    entry_id = (profile or {}).get("fpl_entry_id")
    if saved is None or not entry_id:
        return no_team()
    started = pick_started_gameweek(gameweeks, ctx.now)
    latest = int(started["id"]) if started else 0
    if asked > latest:
        return _not_public(asked, latest)
    free_hit = _free_hit_week(saved)
    # After a Free Hit the manager is back to the squad from the gameweek before it.
    wanted = [asked] if free_hit is None else list(dict.fromkeys([asked, free_hit - 1]))
    try:
        found = ask_fpl(PICKS_LIMIT_S, lambda client: _read(client, int(entry_id), wanted))
    except FplNotFoundError:
        return _no_squad(asked, latest)
    except FEED_FAULTS as exc:
        logger.warning("chat past squad read failed: %s", type(exc).__name__)
        return failure(
            "UNAVAILABLE",
            f"FPL's record of the GW {asked} squad could not be read.",
            hint="Say that squad is not available right now. Do not guess it. The current squad is in CONTEXT.",
        )
    payloads = dict(zip(wanted, found, strict=True))
    if free_hit is None:
        now = _saved_squad(saved)
    else:
        before = payloads[free_hit - 1]
        now = SquadNow(free_hit - 1, [pick.element for pick in before.picks], after_free_hit=free_hit)
    past = payloads[asked]
    meta = next((row for row in gameweeks if int(row["id"]) == asked), {})
    ids = [pick.element for pick in past.picks]
    with ctx.open_conn() as db:
        players = _players(db, season, sorted({*ids, *now.player_ids}))
        scored = player_round_points(db, ids, [asked]) if meta.get("finished") else {}
    points = {player_id: value for (player_id, _round), value in scored.items()}
    data, notes = past_squad_view(asked, past, now, players, points, meta)
    return ok(data, as_of=None, data_version=ctx.data_version, notes=notes)


def _not_public(asked: int, latest: int) -> ToolResult:
    newest = f"The latest published squad is from GW {latest}. " if latest else ""
    return failure(
        "NO_DATA",
        f"The GW {asked} deadline has not passed, so there is no GW {asked} squad yet.",
        hint=f"{newest}The squad for the next deadline is the one in CONTEXT.",
    )


def _no_squad(asked: int, latest: int) -> ToolResult:
    if asked == latest:
        return failure(
            "NO_DATA",
            f"FPL has not published the GW {asked} squads yet.",
            hint="They appear about an hour after the deadline. Say so, and use the squad in CONTEXT.",
        )
    return failure(
        "NOT_FOUND",
        f"FPL has no GW {asked} squad for this team.",
        hint="The team was probably created after that gameweek. Say so. Do not guess who was in it.",
    )


def past_squad_view(
    gameweek: int,
    past: PicksPayload,
    now: SquadNow,
    players: dict[int, dict[str, Any]],
    points: dict[int, int],
    meta: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """The past squad, what has changed since, and how the two may be used."""
    owned = set(now.player_ids)
    picks = sorted(past.picks, key=lambda pick: pick.position)
    chip = _chip(past.active_chip)
    final = bool(meta.get("finished"))

    def who(player_id: int) -> dict[str, Any]:
        return dict(players.get(player_id) or {"id": player_id, "name": str(player_id)})

    def row(pick: Pick) -> dict[str, Any]:
        line = {**who(pick.element), "in_squad_now": pick.element in owned}
        if pick.element in points:
            line["points"] = points[pick.element]
        return line

    captain = next((pick for pick in picks if pick.is_captain), None)
    vice = next((pick for pick in picks if pick.is_vice_captain), None)
    history = past.entry_history
    then = {pick.element for pick in picks}
    left = [who(pick.element) for pick in picks if pick.element not in owned]
    joined = [who(player_id) for player_id in now.player_ids if player_id not in then]
    data: dict[str, Any] = {
        "gw": gameweek,
        "status": "final" if final else "points_can_still_change",
        "points": history.points,
        "transfer_cost": history.event_transfers_cost,
        "average_points": meta.get("average_entry_score") if final else None,
        "chip": _CHIP_LABEL.get(chip, chip) if chip else None,
        "captain": who(captain.element) if captain else None,
        "vice": who(vice.element) if vice else None,
        "starters": [row(pick) for pick in picks if pick.position <= _STARTERS],
        "bench": [row(pick) for pick in picks if pick.position > _STARTERS],
        "squad_now": {"gw": now.gameweek, "left_since": left, "joined_since": joined},
    }
    notes = [
        f"This is the GW {gameweek} squad. It is history: transfers, captain and lineup can only be changed for the next "
        "deadline, from the squad the manager has now.",
        "points are before transfer_cost. A player's own points are before any captain or chip multiplier.",
    ]
    subs = [
        {"on": who(int(sub["element_in"])), "off": who(int(sub["element_out"]))}
        for sub in past.automatic_subs
        if sub.get("element_in") and sub.get("element_out")
    ]
    if subs:
        data["automatic_subs"] = subs
        notes.append("starters is the eleven after automatic_subs. Whoever is off had been picked to start.")
    if captain and vice and vice.multiplier > 1 and captain.multiplier == 0:
        data["armband_went_to_vice"] = True
    notes.extend(_how_to_use(gameweek, chip, now, changed=bool(left or joined)))
    return data, notes


def _how_to_use(gameweek: int, chip: str | None, now: SquadNow, *, changed: bool) -> list[str]:
    notes = []
    if chip == _FREE_HIT:
        notes.append(
            f"GW {gameweek} was a Free Hit. That squad was for one gameweek and went back to the one before it, so "
            "left_since and joined_since are not transfers. Say so."
        )
    if now.after_free_hit is not None:
        notes.append(
            f"The squad in CONTEXT is the GW {now.after_free_hit} Free Hit team, which goes back. For the next deadline the "
            f"manager has the GW {now.gameweek} squad. Advise on that one and say why. scout_my_squad and the other squad "
            "tools still read the Free Hit team, so use scout_targets with player_ids or compare_players for its players."
        )
    if now.published:
        notes.append("FPL hides transfers made since the last deadline, so squad_now may miss some.")
    if not changed:
        notes.append("It has the same 15 players as the squad now, so advice on one is advice on the other.")
    elif chip != _FREE_HIT:
        notes.append(
            "Open by naming who has left and who has joined since. Asked to suggest changes, suggest them to the squad now, "
            "for the next deadline. Never tell the manager to sell a player with in_squad_now false."
        )
    else:
        notes.append("Suggest changes to the squad now, for the next deadline, and never to the Free Hit team.")
    return notes


get_my_past_squad = BoundTool(
    name="get_my_past_squad",
    description=(
        "The user's own squad in an earlier gameweek of this season: the eleven, bench, captain, vice, chip played and "
        "points, with who has left and who has joined since. Use for 'my GW16 team', 'who did I captain in GW 12', "
        "'the team I had before my wildcard'. For the squad they have now, use get_my_team."
    ),
    args_model=PastSquadArgs,
    handler=_run,
    timeout_s=TOOL_TIMEOUT_S,
    result_token_cap=3500,
    needs_conn=False,
    uses_web=True,
)
