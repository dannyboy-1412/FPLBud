"""The manager's own season: rank, points week by week, chips, bench points and mini-leagues.

FPL publishes these for every entry. They are read when asked for, because rank moves during a gameweek
and the last ingest does not hold it. The entry id comes from the session, never from the model.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from pydantic import BaseModel

from api.chat.context import pounds
from api.chat.tools.common import NoArgs, ok
from api.chat.tools.fpl_feed import FEED_FAULTS, TOOL_TIMEOUT_S, ask_fpl
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.client import FplClient
from fplcore.db import chat_repo
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import season_gameweeks
from fplcore.models import Entry, EntryHistory
from fplcore.stats.season import season_rows, season_summary

logger = logging.getLogger("fplbud.chat")

MAX_LEAGUES = 15
# Room for one retry when a request times out.
SEASON_LIMIT_S = 10.0
# FPL marks leagues made by managers "x" and its own (country, club, overall) "s".
_MANAGER_MADE = "x"


async def _read(client: FplClient, entry_id: int) -> tuple[Entry, EntryHistory]:
    entry, history = await asyncio.gather(client.entry(entry_id), client.entry_history(entry_id))
    return entry, history


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del args, conn
    with ctx.open_conn() as db:
        profile = chat_repo.profile_for_chat(db, ctx.user_id) if ctx.has_team else None
        gameweeks = {int(row["id"]): dict(row) for row in season_gameweeks(db, ctx.season_id or current_season_id(db))}
    entry_id = (profile or {}).get("fpl_entry_id")
    if not entry_id:
        return failure(
            "NO_TEAM_SAVED",
            "Save a team on the dashboard first.",
            hint="Rank and season history need a saved FPL team.",
        )
    try:
        entry, history = ask_fpl(SEASON_LIMIT_S, lambda client: _read(client, int(entry_id)))
    except FEED_FAULTS as exc:
        logger.warning("chat season read failed: %s", type(exc).__name__)
        return failure(
            "UNAVAILABLE",
            "FPL's season record could not be read.",
            hint="Say rank and season history are not available right now. Do not guess them.",
        )
    return ok(season_view(entry, history, gameweeks), as_of=None, data_version=ctx.data_version, notes=_NOTES)


_NOTES = [
    "overall_rank is live, and moves until the gameweek is final.",
    "last_gameweek is the latest finished one. Use it when the user says last gameweek or last week. The one marked "
    "still_being_played is this gameweek.",
    "points are before the transfer cost in hit. average is null for a gameweek that is not final.",
    "In mini_leagues, moved is places gained since the last gameweek; a minus means places lost. "
    "Other managers' names and points are not available.",
]


def season_view(entry: Entry, history: EntryHistory, gameweeks: dict[int, dict[str, Any]]) -> dict[str, Any]:
    rows = season_rows(history.current, gameweeks, history.chips)
    final = [row for row in rows if (gameweeks.get(int(row["event"])) or {}).get("finished")]
    # A gameweek still being played is not anybody's worst one yet.
    summary = season_summary(final)
    return {
        "overall_rank": entry.summary_overall_rank,
        "team_value_m": pounds(entry.last_deadline_value),
        "bank_m": pounds(entry.last_deadline_bank),
        "last_gameweek": _line(final[-1], final) if final else None,
        "finished_gameweeks": {
            "count": len(final),
            "total_points": summary["total_points"],
            "best": _gameweek(summary["best_gw"]),
            "worst": _gameweek(summary["worst_gw"]),
            "above_average": summary["gws_above_average"],
            "bench_points_total": summary["bench_points_total"],
            "hit_cost_total": summary["hit_cost_total"],
        },
        "gameweeks": [_line(row, final) for row in rows],
        "mini_leagues": _leagues(entry.leagues),
        "past_seasons": [
            {"season": str(row.get("season_name")), "points": row.get("total_points"), "rank": row.get("rank")}
            for row in history.past
        ],
    }


def _gameweek(row: dict[str, Any] | None) -> dict[str, Any] | None:
    return {"gw": row["event"], "points": row["points"]} if row else None


def _line(row: dict[str, Any], final: list[dict[str, Any]]) -> dict[str, Any]:
    done = row in final
    line = {
        "gw": row["event"],
        "points": row["points"],
        "average": row["average"] if done else None,
        "gw_rank": row["rank"],
        "overall_rank": row["overall_rank"] if done else None,
        "bench": row["points_on_bench"],
        "transfers": row["transfers"],
        "hit": row["hit_cost"],
        "value_m": pounds(row["value"]),
    }
    if row["chip"]:
        line["chip"] = row["chip"]
    if not done:
        line["still_being_played"] = True
    return line


def _leagues(raw: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The leagues managers made. FPL's own country and club leagues only repeat the overall rank."""
    found = []
    for kind, label in (("classic", "classic"), ("h2h", "head-to-head")):
        for league in (raw or {}).get(kind) or []:
            if not isinstance(league, dict) or league.get("league_type") != _MANAGER_MADE:
                continue
            rank, last = league.get("entry_rank"), league.get("entry_last_rank")
            row = {"name": str(league.get("name") or ""), "type": label, "rank": rank, "of": league.get("rank_count")}
            if rank and last:
                row["moved"] = int(last) - int(rank)
            found.append(row)
    return sorted(found, key=lambda row: row["of"] or 0)[:MAX_LEAGUES]


get_my_season = BoundTool(
    name="get_my_season",
    description=(
        "The user's own FPL season: live overall rank, points and rank for every gameweek, best and worst gameweek, "
        "points left on the bench, hits, chips played, team value, their position in each mini-league, and past "
        "seasons. Use for 'what's my rank', 'how is my season going', 'my best gameweek', 'how am I doing in my "
        "mini-league', 'points on my bench'."
    ),
    args_model=NoArgs,
    handler=_run,
    timeout_s=TOOL_TIMEOUT_S,
    result_token_cap=4500,
    needs_conn=False,
    uses_web=True,
)
