"""The gameweek being played: scores, and points as they stand.

Everything else the agent reads comes from the last ingest. This goes to FPL's live feed, so it waits
on the web without holding a database connection. The feed is the same for everyone and changes about
once a minute, so one copy is kept for that long.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from api.chat.tools.fpl_feed import FEED_FAULTS, TOOL_TIMEOUT_S, SharedRead, ask_fpl
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.client import FplClient
from fplcore.db import chat_repo
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import started_gameweek
from fplcore.models import LiveFixture, LiveStats, PicksPayload
from fplcore.stats.live import (
    match_days,
    match_rows,
    match_state,
    player_row,
    provisional_bonus,
    squad_live,
)

logger = logging.getLogger("fplbud.chat")

PICKS_LIMIT_S = 4.0
# How long an outage is remembered. Short, because there are no stored live scores to give instead.
RETRY_SECONDS = 20.0
MAX_PLAYERS = 15


class LiveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    player_ids: list[int] | None = Field(default=None, max_length=MAX_PLAYERS)


@dataclass(frozen=True)
class Feed:
    gameweek: int
    stats: dict[int, LiveStats]
    fixtures: list[LiveFixture]
    read_at: datetime
    bonus: dict[int, int] = field(default_factory=dict)


class _Outage:
    """Remembers for a short while that FPL is not answering."""

    def __init__(self) -> None:
        self._until = 0.0

    def on(self) -> bool:
        return time.monotonic() < self._until

    def seen(self) -> None:
        self._until = time.monotonic() + RETRY_SECONDS

    def clear(self) -> None:
        self._until = 0.0


picks_outage = _Outage()


async def _read_feed(client: FplClient, gameweek: int) -> Feed:
    live, fixtures = await asyncio.gather(client.event_live(gameweek), client.event_fixtures(gameweek))
    bonus: dict[int, int] = {}
    for fixture in fixtures:
        for player_id, value in provisional_bonus(fixture).items():
            bonus[player_id] = bonus.get(player_id, 0) + value
    return Feed(
        gameweek=gameweek,
        stats={row.id: row.stats for row in live.elements},
        fixtures=sorted(fixtures, key=lambda row: (row.kickoff_time is None, row.kickoff_time, row.id)),
        read_at=datetime.now(UTC),
        bonus=bonus,
    )


feed_cache = SharedRead(_read_feed, limit_s=6.0, keep_s=60.0, retry_s=RETRY_SECONDS, wait_for_others=True)


def _picks(entry_id: int, gameweek: int) -> PicksPayload | None:
    # The feed can come from memory while FPL is down, so an outage has to be noticed here too.
    if picks_outage.on():
        return None
    try:
        return ask_fpl(PICKS_LIMIT_S, lambda client: client.entry_picks(entry_id, gameweek))
    except FEED_FAULTS as exc:
        logger.warning("chat live picks failed: %s", type(exc).__name__)
        if _is_outage(exc):
            picks_outage.seen()
        return None


def _is_outage(exc: Exception) -> bool:
    """FPL itself is in trouble, rather than this one manager's picks."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, (httpx.TransportError, TimeoutError))


def _players(conn: Any, season: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        """
        select p.id, p.web_name, p.team_id, t.short_name as team_short
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.id = any(%s)
        """,
        [season, ids],
    ).fetchall()
    return {int(row["id"]): dict(row) for row in rows}


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del conn
    parsed = LiveArgs.model_validate(args.model_dump())
    with ctx.open_conn() as db:
        season = ctx.season_id or current_season_id(db)
        started = started_gameweek(db, season, ctx.now)
        teams = {
            int(row["id"]): str(row["short_name"])
            for row in db.execute("select id, short_name from teams where season_id = %s", [season])
        }
        profile = chat_repo.profile_for_chat(db, ctx.user_id) if ctx.has_team else None
    if started is None:
        return failure("NO_DATA", "The first gameweek has not started yet.")
    gameweek = int(started["id"])
    try:
        feed = feed_cache.get(gameweek)
    except FEED_FAULTS:
        return failure(
            "UNAVAILABLE",
            "FPL's live scores could not be read.",
            hint="Say live points are not available right now. Do not guess them from earlier data.",
        )
    entry_id = (profile or {}).get("fpl_entry_id")
    picks = _picks(int(entry_id), gameweek) if entry_id else None
    asked = parsed.player_ids or []
    wanted = {*asked, *(pick.element for pick in picks.picks)} if picks else set(asked)
    with ctx.open_conn() as db:
        players = _players(db, season, sorted(wanted))
    rows = {
        player_id: player_row(player, feed.stats.get(player_id), feed.fixtures, feed.bonus)
        for player_id, player in players.items()
    }
    # FPL marks a fixture finished only once its points are final.
    confirmed = bool(feed.fixtures) and all(row.finished for row in feed.fixtures)
    over = all(match_state(row) == "finished" for row in feed.fixtures)
    data: dict[str, Any] = {
        "gw": gameweek,
        "status": "final" if confirmed else "waiting_for_final_points" if over else "in_progress",
        "average_points": started.get("average_entry_score"),
        "matches": match_rows(feed.fixtures, teams, ctx.now),
    }
    notes = ["Points already scored, not a forecast. Say when a match was played as its day gives it."]
    if picks is not None and all(pick.element in rows for pick in picks.picks):
        data["my_team"] = squad_live(picks, rows, confirmed=confirmed)
        if not confirmed:
            notes.append(
                "Automatic subs and a move of the armband to the vice-captain happen when the gameweek ends, "
                "so my_team points can still change."
            )
    elif ctx.has_team:
        notes.append("The manager's own picks could not be read. Say so if they asked about their team.")
    if asked:
        data["players"] = [
            {**rows[player_id], "match_days": match_days(int(players[player_id]["team_id"]), feed.fixtures, ctx.now)}
            for player_id in asked
            if player_id in rows
        ]
    if feed.bonus:
        notes.append("Provisional bonus is how it stands now. It is included in points and can change.")
    return ToolResult(ok=True, data=data, as_of=feed.read_at.isoformat(), data_version=ctx.data_version, notes=notes)


get_live_gameweek = BoundTool(
    name="get_live_gameweek",
    description=(
        "Live scores and points for the gameweek being played, or the last one if none is. Returns every match "
        "with its score, and the user's own team: points so far, captain, who is playing and who is still to play. "
        "Set player_ids to add other players. Use it for 'how is my team doing', 'what's the score' and 'how many "
        "points did I get'. It is about points already scored, never about a match not yet played."
    ),
    args_model=LiveArgs,
    handler=_run,
    timeout_s=TOOL_TIMEOUT_S,
    result_token_cap=4500,
    needs_conn=False,
    uses_web=True,
)
