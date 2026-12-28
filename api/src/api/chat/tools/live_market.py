"""FPL's own prices, transfer counts and season totals, kept in memory while the stored ones fall short.

The stored figures come from the daily ingest. They miss a gameweek that is still on, and FPL sets its transfer
counts back to zero at each deadline. During those spells a timer reads FPL every ten minutes, so a question
never waits for FPL: it uses the copy in memory, or the stored figures when there is no recent one.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg_pool import ConnectionPool

from api.chat.tools.fpl_feed import FEED_FAULTS, ask_fpl
from api.chat.tools.reading import unsettled_gameweek
from fplcore.client import FplClient
from fplcore.db import pooled_connection
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import started_gameweek

logger = logging.getLogger("fplbud.chat")

# How often to see whether a read is due. After a failed read this is also when the next one is tried.
CHECK_SECONDS = 60.0
REFRESH_AFTER = timedelta(minutes=10)
# In an FPL outage the last copy is used for this long.
MAX_AGE = timedelta(minutes=30)
# Nobody is waiting for this read, so there is time for retries.
READ_LIMIT_S = 20.0

_FIELDS = (
    "now_cost",
    "cost_change_event",
    "cost_change_start",
    "selected_by_percent",
    "transfers_in_event",
    "transfers_out_event",
    "form",
    "points_per_game",
    "total_points",
    "goals_scored",
    "assists",
    "clean_sheets",
    "bonus",
    "bps",
    "defensive_contribution",
    "minutes",
    "starts",
    "expected_goals",
    "expected_assists",
    "expected_goal_involvements",
)


@dataclass(frozen=True)
class LiveMarket:
    # The gameweek FPL itself calls current. Until it moves on after a deadline, the counts are the old ones.
    gameweek: int | None
    players: dict[int, dict[str, Any]]
    read_at: datetime


_latest: LiveMarket | None = None


def market_copy(gameweek: int, max_age: timedelta = MAX_AGE) -> LiveMarket | None:
    """FPL's figures for the gameweek that has started, or None when the stored ones have to do."""
    copy = _latest
    if copy is None or copy.gameweek != gameweek or datetime.now(UTC) - copy.read_at >= max_age:
        return None
    return copy


def counts_reset_in(conn: Any, season: str, now: datetime | None) -> int | None:
    """The gameweek whose deadline has passed since the stored counts were read. FPL resets them at each one."""
    started = started_gameweek(conn, season, now)
    row = conn.execute("select max(updated_at) as read_at from players where season_id = %s", [season]).fetchone()
    if started is None or row is None or row["read_at"] is None or row["read_at"] >= started["deadline_time"]:
        return None
    return int(started["id"])


def _gameweek_to_cover(conn: Any, now: datetime) -> int | None:
    """The gameweek the stored figures miss something of, or None while they are complete."""
    season = current_season_id(conn)
    unsettled = unsettled_gameweek(conn, season, now)
    return unsettled if unsettled is not None else counts_reset_in(conn, season, now)


def refresh_if_due(pool: ConnectionPool) -> None:
    global _latest
    with pooled_connection(pool) as conn:
        gameweek = _gameweek_to_cover(conn, datetime.now(UTC))
    if gameweek is None or market_copy(gameweek, REFRESH_AFTER) is not None:
        return
    try:
        _latest = ask_fpl(READ_LIMIT_S, _read)
    except FEED_FAULTS as exc:
        logger.warning("chat live market read failed: %s", type(exc).__name__)


async def _read(client: FplClient) -> LiveMarket:
    feed = await client.bootstrap_static()
    return LiveMarket(
        gameweek=next((event.id for event in feed.events if event.is_current), None),
        players={row.id: {key: getattr(row, key) for key in _FIELDS} for row in feed.elements},
        read_at=datetime.now(UTC),
    )


async def refresh_loop(pool: ConnectionPool) -> None:
    """Takes the pool so that a check still running when the server stops cannot open a new one."""
    while True:
        try:
            await asyncio.to_thread(refresh_if_due, pool)
        except Exception:
            logger.exception("chat live market check failed")
        await asyncio.sleep(CHECK_SECONDS)
