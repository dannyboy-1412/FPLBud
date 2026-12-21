"""Full scouting report on one player: this season, recent matches, fixtures, peers, past seasons."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from api.chat.context import pounds
from api.chat.tools.common import ok
from api.chat.tools.reading import lookup_as_of, matches_by_team, with_matches
from api.services import ranked_players
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import DEFAULT_WEIGHTS, POSITION_SHORT
from fplcore.db.history_repo import past_player_matches
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import (
    current_player_rows,
    fixtures_for,
    next_gw_id,
    player_recent_matches,
    player_season_matches,
)
from fplcore.stats.analysis import (
    appearance_summary,
    finishing_read,
    per90,
    position_ranks,
    score_text,
    season_lines,
    season_profile,
    trend,
)
from fplcore.stats.player_record import build_player_record

RECENT_MATCHES = 6
FIXTURE_HORIZON = 5
RANK_MIN_MINUTES = 270


class AnalysePlayerArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    player_id: int


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = AnalysePlayerArgs.model_validate(args.model_dump())
    try:
        season = ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    player = _player(conn, season, parsed.player_id)
    if player is None:
        return failure("NOT_FOUND", "No player with that id.", hint="Use resolve_players.")
    player_id = int(player["id"])
    position = int(player["position_id"])
    profile = season_profile(player)
    season_rows = player_season_matches(conn, season, player_id)
    record = build_player_record(season_rows)
    recent_rows = player_recent_matches(conn, season, player_id, RECENT_MATCHES)
    recent = appearance_summary(recent_rows)
    peers = current_player_rows(conn, position=position)
    past = past_player_matches(conn, int(player["code"])) if player.get("code") else []
    notes = [
        "Season figures are FPL's own totals. recent covers the latest "
        f"{RECENT_MATCHES} matches kept in detail. past_seasons come from FPL's archived match data.",
    ]
    if not past:
        notes.append("No earlier Premier League seasons on record for this player.")
    return ok(
        {
            "id": player_id,
            "name": player["web_name"],
            "team": player["team_short"],
            "position": POSITION_SHORT.get(position, "?"),
            "status": player.get("status"),
            "chance": player.get("chance_of_playing_next_round"),
            "news": player.get("news") or "",
            "market": _market(player),
            "set_pieces": _set_pieces(player),
            "season": {**profile, "finishing": finishing_read(profile["goals_minus_xg"], profile["xg"])},
            "season_record": _season_record(season_rows, record),
            "recent": _recent(recent_rows, recent, profile),
            "position_ranks": position_ranks(player_id, peers, min_minutes=RANK_MIN_MINUTES),
            "fixtures": _fixtures(ctx, conn, season, player),
            "past_seasons": season_lines(past)[:4],
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=notes,
    )


def _player(conn: Any, season: str, player_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        select p.*, t.short_name as team_short
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.id = %s
        """,
        [season, player_id],
    ).fetchone()
    return dict(row) if row else None


def _market(player: dict[str, Any]) -> dict[str, Any]:
    now = int(player.get("now_cost") or 0)
    start = now - int(player.get("cost_change_start") or 0)
    transfers_in = int(player.get("transfers_in_event") or 0)
    transfers_out = int(player.get("transfers_out_event") or 0)
    return {
        "price_m": pounds(now),
        "start_price_m": pounds(start),
        "price_change_m": pounds(now - start),
        "own": float(player.get("selected_by_percent") or 0),
        "transfers_in_gw": transfers_in,
        "transfers_out_gw": transfers_out,
        "net_transfers_gw": transfers_in - transfers_out,
    }


def _set_pieces(player: dict[str, Any]) -> dict[str, Any]:
    return {
        "penalties_order": player.get("penalties_order"),
        "corners_order": player.get("corners_and_indirect_freekicks_order"),
        "free_kicks_order": player.get("direct_freekicks_order"),
    }


def _season_record(rows: list[dict[str, Any]], record: dict[str, Any]) -> dict[str, Any]:
    summary = appearance_summary(rows)
    played_last6 = rows[:RECENT_MATCHES]
    return {
        "matches": len(rows),
        **{
            key: summary[key]
            for key in (
                "apps",
                "starts",
                "goal_or_assist_apps",
                "return_rate_pct",
                "hauls_10_plus",
                "blanks_2_or_less",
                "early_subs",
            )
        },
        "starts_last6": sum(1 for row in played_last6 if int(row.get("starts") or 0) > 0),
        "ppg_home": record["by_venue"]["home"]["points_per_appearance"],
        "ppg_away": record["by_venue"]["away"]["points_per_appearance"],
        "ppg_easy_fdr": record["by_fdr"]["easy"]["points_per_appearance"],
        "ppg_medium_fdr": record["by_fdr"]["medium"]["points_per_appearance"],
        "ppg_hard_fdr": record["by_fdr"]["hard"]["points_per_appearance"],
    }


def _recent(rows: list[dict[str, Any]], summary: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    minutes = int(summary["minutes"])
    xgi90 = summary.get("xgi_per90")
    return {
        "matches": [
            {
                "gw": int(row["round"]),
                "opp": row["opponent"],
                "home": bool(row["was_home"]),
                "score": score_text(row.get("goals_for"), row.get("goals_against")),
                "mins": int(row["minutes"]),
                "pts": int(row["total_points"]),
                "g": int(row["goals_scored"]),
                "a": int(row["assists"]),
                "xgi": round(float(row["expected_goals"] or 0) + float(row["expected_assists"] or 0), 2),
                "dc": int(row.get("defensive_contribution") or 0),
                "bps": int(row.get("bps") or 0),
            }
            for row in rows
        ],
        "points": summary["points"],
        "points_per_app": summary["points_per_app"],
        "minutes_per_app": round(minutes / summary["apps"]) if summary["apps"] else None,
        "xgi_per90": xgi90,
        "points_per90": per90(summary["points"], minutes),
        "xgi_trend_vs_season": trend(xgi90, profile["xgi_per90"]),
    }


def _fixtures(ctx: ToolContext, conn: Any, season: str, player: dict[str, Any]) -> list[dict[str, Any]]:
    team_id = int(player["team_id"])
    projected = ranked_players(conn, weights=ctx.weights or DEFAULT_WEIGHTS, horizon=FIXTURE_HORIZON)
    row = next((item for item in projected if int(item["id"]) == int(player["id"])), {})
    by_gw = [{"gw": item["gw"], "proj": item["proj"]} for item in row.get("by_gw") or []]
    if not by_gw:
        start = next_gw_id(conn, season)
        by_gw = [{"gw": start + offset, "proj": None} for offset in range(FIXTURE_HORIZON)]
    gws = [int(item["gw"]) for item in by_gw]
    lookup = matches_by_team(fixtures_for(conn, season, gws, team_id))
    return with_matches(by_gw[:FIXTURE_HORIZON], team_id, lookup)


analyse_player = BoundTool(
    name="analyse_player",
    description=(
        "Full scouting report on one player: price trend, set pieces, season totals with xG, xA and "
        "per-90 rates, finishing against xG, minutes security, return and haul rates, home/away and "
        "FDR splits, the last 6 matches, rank among same-position players, the next 5 fixtures with "
        "projections, and earlier seasons. Use for 'analyse X', 'is X worth it', 'tell me everything'."
    ),
    args_model=AnalysePlayerArgs,
    handler=_run,
    result_token_cap=2600,
)
