"""The gameweek being played: scores, and points as they stand.

Everything else the agent reads comes from the last ingest. This goes to FPL's live feed, so it waits
on the web without holding a database connection. The feed is the same for everyone and changes about
once a minute, so one copy is kept for that long.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.client import FplClient, FplNotFoundError
from fplcore.db import chat_repo
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import started_gameweek
from fplcore.models import LiveFixture, LiveStats, PicksPayload
from fplcore.settings import Settings, get_settings
from fplcore.stats.live import (
    match_days,
    match_rows,
    match_state,
    player_row,
    provisional_bonus,
    squad_live,
)

logger = logging.getLogger("fplbud.chat")

FEED_SECONDS = 60.0
REQUEST_TIMEOUT_S = 6.0
# Limits on a whole read, retries included. The client's own timeout restarts with every chunk.
FEED_LIMIT_S = 6.0
PICKS_LIMIT_S = 4.0
# How long an outage is remembered. Short, because there are no stored live scores to give instead.
RETRY_SECONDS = 20.0
TOOL_TIMEOUT_S = 25.0
MAX_PLAYERS = 15
FEED_FAULTS = (httpx.HTTPError, FplNotFoundError, ValidationError, ValueError, RuntimeError, TimeoutError)

ClientFactory = Callable[[Settings], FplClient]
client_factory: ClientFactory = FplClient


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


@dataclass
class _Read:
    """One read of the feed, shared by everyone who asks while it is going on or still counts."""

    gameweek: int
    answer: Future[Feed]
    deadline: float
    ended: float | None = None

    def counts(self, now: float) -> bool:
        if self.answer.done() and self.answer.exception() is None:
            return now - (self.ended or now) < FEED_SECONDS
        # Failed, or still going. One that is past its deadline has failed for everyone waiting.
        return now - min(self.ended or self.deadline, self.deadline) < RETRY_SECONDS


class _FeedCache:
    """The latest read of the feed, good or failed. Callers wait for the one going on, but never past its deadline."""

    def __init__(self) -> None:
        # Held only to look at the read, never while asking FPL.
        self._lock = threading.Lock()
        self._read: _Read | None = None

    def get(self, gameweek: int) -> Feed:
        with self._lock:
            now = time.monotonic()
            read = self._read
            if read is None or read.gameweek != gameweek or not read.counts(now):
                read = self._read = _start_read(gameweek, now)
        return read.answer.result(timeout=max(read.deadline - now, 0.0))

    def clear(self) -> None:
        with self._lock:
            self._read = None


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


feed_cache = _FeedCache()
picks_outage = _Outage()


def ask_fpl[T](work: Callable[[FplClient], Awaitable[T]]) -> T:
    async def run() -> T:
        settings = get_settings().model_copy(update={"fpl_request_timeout_seconds": REQUEST_TIMEOUT_S})
        async with client_factory(settings) as client:
            return await work(client)

    # Tools run in worker threads, which have no event loop of their own.
    return asyncio.run(run())


def _ask_within[T](limit_s: float, work: Callable[[FplClient], Awaitable[T]]) -> Future[T]:
    """Ask FPL in a thread of its own, giving up after limit_s.

    A stuck address lookup cannot be cancelled, and asyncio.run waits for it. With a future the caller
    can stop waiting on time even then.
    """
    answer: Future[T] = Future()

    def read() -> None:
        try:
            result = ask_fpl(lambda client: asyncio.wait_for(work(client), limit_s))
        except BaseException as exc:
            answer.set_exception(exc)
        else:
            answer.set_result(result)

    threading.Thread(target=read, name="chat-live-read", daemon=True).start()
    return answer


def _start_read(gameweek: int, now: float) -> _Read:
    answer = _ask_within(FEED_LIMIT_S, lambda client: _read_feed(client, gameweek))
    read = _Read(gameweek, answer, deadline=now + FEED_LIMIT_S)

    def ended(_answer: Future[Feed]) -> None:
        read.ended = time.monotonic()

    answer.add_done_callback(ended)
    return read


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


def _picks(entry_id: int, gameweek: int) -> PicksPayload | None:
    # The feed can come from memory while FPL is down, so an outage has to be noticed here too.
    if picks_outage.on():
        return None
    try:
        return _ask_within(PICKS_LIMIT_S, lambda client: client.entry_picks(entry_id, gameweek)).result(PICKS_LIMIT_S)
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
    except FEED_FAULTS as exc:
        logger.warning("chat live feed failed: %s", type(exc).__name__)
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
