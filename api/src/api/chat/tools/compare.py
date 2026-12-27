from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.context import pounds
from api.chat.tools.common import ok
from api.chat.tools.judging import GRADE_NOTE, PROSE_KEYS, edges, evidence, judge, tiers
from api.chat.tools.reading import lookup_as_of, user_snapshot
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import POSITION_SHORT
from fplcore.player_case import PlayerCase

Horizon = Literal[1, 2, 3, 4, 5]


class CompareArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    player_ids: list[int] = Field(min_length=2, max_length=3)
    horizon: Horizon = 3


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = CompareArgs.model_validate(args.model_dump())
    judged = judge(ctx, conn, user_snapshot(ctx, conn), weeks=parsed.horizon)
    ids = [player_id for player_id in dict.fromkeys(parsed.player_ids) if judged and player_id in judged.options]
    if judged is None or len(ids) < 2:
        return failure("NOT_FOUND", "Need at least two known players.", hint="Use search_players for the ids.")
    cases = [judged.case(player_id) for player_id in ids]
    return ok(
        {"players": [_player(case) for case in cases], "favours": edges(cases)},
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            GRADE_NOTE,
            "favours names the player each kind of evidence prefers for the next gameweek. They do not count equally: "
            "for goalkeepers and defenders the opponent matters most, for others the chances do.",
        ],
    )


def _player(case: PlayerCase) -> dict[str, Any]:
    option = case.option
    return {
        "id": case.id,
        "name": case.name,
        "team": case.club.short,
        "pos": POSITION_SHORT.get(option.position_id, "?"),
        "price_m": pounds(option.cost),
        "own": option.projection.selected_by_percent if option.projection else None,
        "in_squad": option.in_squad,
        "status": case.status,
        "chance": case.chance,
        "news": case.news,
        "evidence": evidence(case),
        "weeks": tiers(case),
    }


compare_players = BoundTool(
    name="compare_players",
    description=(
        "Two or three players side by side: graded evidence on minutes, chances, returns and the opponent, which "
        "player each part favours, and their opponents over the horizon. Use for 'X or Y'."
    ),
    args_model=CompareArgs,
    handler=_run,
    timeout_s=15.0,
    long_text_keys=PROSE_KEYS,
    result_token_cap=3500,
)
