from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from api.chat.context import pounds
from api.chat.tools.common import ok
from api.chat.tools.reading import lookup_as_of, matches_by_team, with_matches
from api.chat.tools.shape import chat_gw
from api.services import player_detail, ranked_players
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import DEFAULT_WEIGHTS, POSITION_SHORT
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import fixtures_for, next_gw_id, team_recent_attack
from fplcore.metrics.breakdown import opponent_attack_sample, projection_breakdown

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
    ranked = {
        int(row["id"]): row
        for row in ranked_players(conn, weights=ctx.weights or DEFAULT_WEIGHTS, horizon=parsed.horizon)
    }
    row = ranked.get(int(player["id"]), {})
    season, fixture_rows = _upcoming(conn, int(player["team_id"]), parsed.horizon)
    by_gw = [
        chat_gw(item)
        for item in with_matches(list(row.get("by_gw") or [])[: parsed.horizon], int(player["team_id"]), matches_by_team(fixture_rows))
    ]
    mean_xg, sample_n = _opponent_sample(conn, season, int(player["team_id"]), fixture_rows)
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
            "proj": row.get("proj"),
            "by_gw": by_gw,
            "recent": history,
            "breakdown": _breakdown(row, int(player["position_id"]), mean_xg, sample_n),
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
    )


def _upcoming(conn: Any, team_id: int, horizon: int) -> tuple[str | None, list[dict[str, Any]]]:
    try:
        season = current_season_id(conn)
        start = next_gw_id(conn, season)
    except RuntimeError:
        return None, []
    return season, fixtures_for(conn, season, [start + offset for offset in range(horizon)], team_id)


def _opponent_sample(
    conn: Any,
    season: str | None,
    team_id: int,
    fixtures: list[dict[str, Any]],
) -> tuple[float | None, int]:
    if not season:
        return None, 0
    opponent_id = _next_opponent_id(team_id, fixtures)
    if opponent_id is None:
        return None, 0
    return opponent_attack_sample(team_recent_attack(conn, season, opponent_id))


def _next_opponent_id(team_id: int, fixtures: list[dict[str, Any]]) -> int | None:
    for row in fixtures:
        event = row.get("event")
        if event is None:
            continue
        if int(row["team_h"]) == team_id:
            return int(row["team_a"])
        if int(row["team_a"]) == team_id:
            return int(row["team_h"])
    return None


def _breakdown(
    row: dict[str, Any],
    position_id: int,
    opponent_xg: float | None,
    opponent_matches: int,
) -> dict[str, Any] | None:
    by_gw = list(row.get("by_gw") or [])
    if not by_gw:
        return None
    gw = by_gw[0]
    return projection_breakdown(
        scores=row.get("scores") if isinstance(row.get("scores"), dict) else {},
        weights=row.get("effective_weights") if isinstance(row.get("effective_weights"), dict) else None,
        fixture_count=int(gw.get("fixture_count") or 0),
        availability=float(gw.get("availability") or 0.0),
        playing_share=float(gw.get("playing_share") or 0.0),
        position_id=position_id,
        opponent_xg=opponent_xg,
        opponent_matches=opponent_matches,
    )


def _float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except ValueError:
        return None


get_player = BoundTool(
    name="get_player",
    description=(
        "One player's price, status, news, last few matches, projections over 1 to 5 gameweeks, "
        "and a next-gameweek breakdown (component points, minutes_share, windows; keepers and "
        "defenders also get a clean-sheet chance). Not a season record by fixture difficulty."
    ),
    args_model=PlayerArgs,
    handler=_run,
)
