"""Stat leaderboards over the whole season or the latest few gameweeks, with filters."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.context import pounds
from api.chat.tools.clubs import one_club, season_clubs
from api.chat.tools.common import ok
from api.chat.tools.live import FEED_FAULTS, TOOL_TIMEOUT_S
from api.chat.tools.market import LiveMarket, market_cache
from api.chat.tools.reading import coverage_note, lookup_as_of
from fplcore.chat.clubs import ClubRecord
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import MATCH_STATS_RETENTION_ROUNDS, POSITION_IDS, POSITION_SHORT
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import current_player_rows, player_window_totals, started_gameweek
from fplcore.stats.analysis import per90

logger = logging.getLogger("fplbud.chat")

MAX_LISTED = 15
Stat = Literal[
    "total_points",
    "points_per_game",
    "points_per90",
    "form",
    "goals",
    "assists",
    "goal_involvements",
    "xg",
    "xa",
    "xgi",
    "xg_per90",
    "xa_per90",
    "xgi_per90",
    "goals_minus_xg",
    "bonus",
    "bps",
    "clean_sheets",
    "saves",
    "defensive_contribution",
    "points_per_m",
    "minutes",
    "starts",
    "ownership",
    "net_transfers",
    "price_rise",
]
SEASON_ONLY = {"form", "ownership", "net_transfers", "price_rise"}
WINDOW_ONLY = {"saves"}
RATE_STATS = {"points_per_game", "points_per90", "xg_per90", "xa_per90", "xgi_per90", "points_per_m"}


class LeadersArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stat: Stat
    position: Literal["GKP", "DEF", "MID", "FWD"] | None = None
    team: str | None = Field(default=None, min_length=2, max_length=40)
    max_price_m: float | None = Field(default=None, ge=3.5, le=16)
    max_ownership: float | None = Field(default=None, ge=0, le=100)
    last_n_gws: int | None = Field(default=None, ge=1, le=MATCH_STATS_RETENTION_ROUNDS)
    lowest_first: bool = False
    limit: int | None = Field(default=None, ge=1, le=MAX_LISTED)


def _f(value: object) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return float(str(value))
    except ValueError:
        return 0.0


def _values(row: dict[str, Any]) -> dict[str, Callable[[], float | None]]:
    minutes = int(_f(row.get("minutes")))
    xg, xa = _f(row.get("expected_goals")), _f(row.get("expected_assists"))
    goals, assists = _f(row.get("goals_scored")), _f(row.get("assists"))
    points = _f(row.get("total_points"))
    apps = int(_f(row.get("apps")))
    price = _f(row.get("now_cost")) / 10
    return {
        "total_points": lambda: points,
        "points_per_game": lambda: round(points / apps, 1) if apps else _f(row.get("points_per_game")),
        "points_per90": lambda: per90(points, minutes),
        "form": lambda: _f(row.get("form")),
        "goals": lambda: goals,
        "assists": lambda: assists,
        "goal_involvements": lambda: goals + assists,
        "xg": lambda: round(xg, 2),
        "xa": lambda: round(xa, 2),
        "xgi": lambda: round(xg + xa, 2),
        "xg_per90": lambda: per90(xg, minutes),
        "xa_per90": lambda: per90(xa, minutes),
        "xgi_per90": lambda: per90(xg + xa, minutes),
        "goals_minus_xg": lambda: round(goals - xg, 2),
        "bonus": lambda: _f(row.get("bonus")),
        "bps": lambda: _f(row.get("bps")),
        "clean_sheets": lambda: _f(row.get("clean_sheets")),
        "saves": lambda: _f(row.get("saves")),
        "defensive_contribution": lambda: _f(row.get("defensive_contribution")),
        "points_per_m": lambda: round(points / price, 1) if price else None,
        "minutes": lambda: float(minutes),
        "starts": lambda: _f(row.get("starts")),
        "ownership": lambda: _f(row.get("selected_by_percent")),
        "net_transfers": lambda: _f(row.get("transfers_in_event")) - _f(row.get("transfers_out_event")),
        "price_rise": lambda: pounds(row.get("cost_change_start")),
    }


def _live_totals() -> LiveMarket | None:
    try:
        return market_cache.get()
    except FEED_FAULTS as exc:
        logger.warning("chat live totals failed: %s", type(exc).__name__)
        return None


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del conn
    parsed = LeadersArgs.model_validate(args.model_dump())
    if parsed.last_n_gws and parsed.stat in SEASON_ONLY:
        return failure(
            "INVALID_ARGUMENT",
            f"{parsed.stat} is a current figure, not a per-gameweek total.",
            hint="Set last_n_gws to null.",
        )
    window_n = parsed.last_n_gws or (MATCH_STATS_RETENTION_ROUNDS if parsed.stat in WINDOW_ONLY else None)
    team_id: int | None = None
    position = POSITION_IDS[parsed.position] if parsed.position else None
    with ctx.open_conn() as db:
        try:
            season = ctx.season_id or current_season_id(db)
        except RuntimeError:
            return failure("NO_DATA", "No season is loaded.")
        if parsed.team:
            club = one_club(parsed.team, season_clubs(db, season))
            if not isinstance(club, ClubRecord):
                return club
            team_id = club.team_id
        players = current_player_rows(db, position=position)
        window = player_window_totals(db, season, window_n) if window_n else {}
        behind = coverage_note(db, season, ctx.now)
        started = started_gameweek(db, season, ctx.now) if behind else None
        as_of = lookup_as_of(db)
    # The stored totals miss a gameweek that is still on. FPL's own do not, but it has none per gameweek here.
    live = _live_totals() if behind and not window_n else None
    if live is not None:
        players = [{**player, **live.players.get(int(player["id"]), {})} for player in players]
        as_of = live.read_at.isoformat()
    rounds = [(int(row["from_gw"]), int(row["to_gw"])) for row in window.values()]
    min_minutes = _min_minutes(parsed.stat, window_n)
    ranked: list[tuple[float, dict[str, Any]]] = []
    for player in players:
        if team_id is not None and int(player["team_id"]) != team_id:
            continue
        if parsed.max_price_m is not None and int(player["now_cost"]) > round(parsed.max_price_m * 10):
            continue
        if parsed.max_ownership is not None and float(player["selected_by_percent"]) > parsed.max_ownership:
            continue
        source = player
        if window_n:
            totals = window.get(int(player["id"]))
            if totals is None:
                continue
            source = {**player, **totals}
        if int(_f(source.get("minutes"))) < min_minutes:
            continue
        value = _values(source)[parsed.stat]()
        if value is None:
            continue
        ranked.append((value, source))
    ranked.sort(key=lambda item: item[0], reverse=not parsed.lowest_first)
    # Equal values share a rank, and everyone level at the top is listed even past the limit asked for.
    values = [value for value, _ in ranked]
    first = values.count(values[0]) if values else 0
    limit = max(parsed.limit or 10, min(first, MAX_LISTED))
    rows = [
        {
            "rank": values.index(value) + 1,
            "id": int(row["id"]),
            "name": row["web_name"],
            "team": row["team_short"],
            "pos": POSITION_SHORT.get(int(row["position_id"]), "?"),
            "price_m": pounds(row["now_cost"]),
            "own": float(row["selected_by_percent"]),
            "value": value,
            "minutes": int(_f(row.get("minutes"))),
            "points": int(_f(row.get("total_points"))),
        }
        for value, row in ranked[:limit]
    ]
    notes = []
    span = "in the window" if window_n else "this season"
    if min_minutes > 1:
        notes.append(f"Only players with at least {min_minutes} minutes {span} are ranked.")
    if 1 < first <= MAX_LISTED:
        notes.append(f"{first} players are level at the top. Name all {first}, not only the first one listed.")
    level = sum(1 for value, _ in ranked[limit:] if value == ranked[limit - 1][0])
    if level:
        notes.append(f"{level} more are level with the last player listed. Say so, or raise limit to name them.")
    if live is not None and started is not None:
        notes.append(
            f"These are FPL's own season totals, read in the last ten minutes. GW {int(started['id'])} is not "
            "settled yet, so they can still change. Say so in one short clause."
        )
    else:
        notes.extend(behind)
    if window_n:
        notes.append("minutes and points are totals in the window.")
    data: dict[str, Any] = {"stat": parsed.stat, "eligible": len(ranked), "players": rows}
    if rounds:
        data["from_gw"] = min(start for start, _ in rounds)
        data["to_gw"] = max(end for _, end in rounds)
    return ok(data, as_of=as_of, data_version=ctx.data_version, notes=notes)


def _min_minutes(stat: str, window_n: int | None) -> int:
    if stat not in RATE_STATS:
        return 1 if stat not in SEASON_ONLY else 0
    return 90 * max(1, (window_n or 6) // 2)


rank_players = BoundTool(
    name="rank_players",
    description=(
        "Leaderboard for one stat: points, points per game or per 90, form, goals, assists, xG, xA, "
        "xGI and their per-90 rates, goals minus xG, bonus, BPS, clean sheets, saves, defensive "
        "contribution, points per £m, minutes, starts, ownership, net transfers or price rise. Filter "
        "by position, club, max price and max ownership. last_n_gws (up to 8) ranks recent form "
        "instead of the season. Use for 'most xG', 'best value defenders', 'top differentials'. "
        "Leave position null unless the user names one: a single call then ranks every position together, "
        "and that answers 'who has the most assists' without reading each player."
    ),
    args_model=LeadersArgs,
    handler=_run,
    timeout_s=TOOL_TIMEOUT_S,
    result_token_cap=1800,
    needs_conn=False,
    uses_web=True,
)
