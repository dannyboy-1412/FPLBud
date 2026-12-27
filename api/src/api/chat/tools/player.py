from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from api.chat.context import pounds
from api.chat.tools.common import ok
from api.chat.tools.reading import lookup_as_of, upcoming_matches
from api.services import player_detail, ranked_players
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import DEFAULT_WEIGHTS, POSITION_SHORT

Horizon = Literal[1, 2, 3, 4, 5]


class PlayerArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    player_id: int
    horizon: Horizon = 1


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = PlayerArgs.model_validate(args.model_dump())
    detail = player_detail(conn, parsed.player_id)
    if detail is None:
        return failure("NOT_FOUND", "No player with that id.", hint="Use search_players.")
    player = detail["player"]
    ranked = ranked_players(conn, weights=ctx.weights or DEFAULT_WEIGHTS, horizon=1)
    row = next((item for item in ranked if int(item["id"]) == int(player["id"])), {})
    history = [
        {
            "round": item.get("round"),
            "points": item.get("total_points"),
            "minutes": item.get("minutes"),
            "xg": _float(item.get("expected_goals")),
            "xa": _float(item.get("expected_assists")),
        }
        for item in list(detail["history"])[:5]
    ]
    return ok(
        {
            "id": int(player["id"]),
            "name": player["web_name"],
            "team": player.get("team_short"),
            "position": POSITION_SHORT.get(int(player["position_id"]), "?"),
            "price_m": pounds(player.get("now_cost")),
            "own": float(player["selected_by_percent"]),
            "status": player.get("status"),
            "chance": player.get("chance_of_playing_next_round"),
            "news": player.get("news") or "",
            "tier_next_gw": row.get("tier"),
            "fixtures": upcoming_matches(conn, int(player["team_id"]), parsed.horizon),
            "recent": history,
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=["This is a lookup. It does not hold enough to judge whether to buy, sell, start or bench him."],
    )


def _float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        return float(value)
    except ValueError:
        return None


get_player = BoundTool(
    name="get_player",
    description=(
        "Quick lookup of one player: price, status, news, next opponents and last few matches. "
        "For a decision use analyse_player, compare_players or scout_targets, which carry the evidence."
    ),
    args_model=PlayerArgs,
    handler=_run,
)
