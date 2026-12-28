from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from api.chat.tools.common import ok
from api.chat.tools.live import FEED_FAULTS, TOOL_TIMEOUT_S, ask_fpl
from api.chat.tools.reading import lookup_as_of
from api.chat.tools.shape import take
from api.services import market_payload
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.constants import PRICE_PRESSURE_CAVEAT
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import started_gameweek

logger = logging.getLogger("fplbud.chat")

MARKET_SECONDS = 600.0
# FPL's figures are a bonus on top of the stored ones, so one short read is enough.
READ_LIMIT_S = 5.0
# How long a failed read is remembered. Until then everyone gets the stored figures at once.
RETRY_SECONDS = 60.0

MarketKind = Literal[
    "top_in",
    "top_out",
    "risers",
    "fallers",
    "movers_24h",
    "likely_to_rise",
    "likely_to_fall",
]


class MarketArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: MarketKind | None = None


_LIVE_FIELDS = (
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
    players: dict[int, dict[str, Any]]
    read_at: datetime


class _MarketCache:
    """One copy of FPL's prices, transfer counts and season totals, shared for a few minutes. The feed is large.

    Callers have stored figures to fall back on, so nobody waits for someone else's read of a slow FPL.
    """

    def __init__(self) -> None:
        # Held only to look at these fields, never while asking FPL.
        self._lock = threading.Lock()
        self._market: LiveMarket | None = None
        self._stored = 0.0
        self._failed: float | None = None
        self._reading = False

    def get(self) -> LiveMarket | None:
        """FPL's figures, or None when they cannot be had now: a read failed lately or is still going on."""
        with self._lock:
            now = time.monotonic()
            if self._market is not None and now - self._stored < MARKET_SECONDS:
                return self._market
            if self._reading or (self._failed is not None and now - self._failed < RETRY_SECONDS):
                return None
            self._reading = True
        market: LiveMarket | None = None
        try:
            market = _read_market()
        except (*FEED_FAULTS, TimeoutError) as exc:
            logger.warning("chat live market read failed: %s", type(exc).__name__)
        finally:
            with self._lock:
                self._reading = False
                self._failed = time.monotonic() if market is None else None
                if market is not None:
                    self._market, self._stored = market, time.monotonic()
        return market

    def clear(self) -> None:
        with self._lock:
            self._market = None
            self._failed = None


def _read_market() -> LiveMarket:
    # The client's own timeout restarts with every chunk, so a trickling reply needs a limit on the whole read.
    feed = ask_fpl(lambda client: asyncio.wait_for(client.bootstrap_static(retries=1), READ_LIMIT_S))
    return LiveMarket(
        {row.id: {key: getattr(row, key) for key in _LIVE_FIELDS} for row in feed.elements},
        datetime.now(UTC),
    )


market_cache = _MarketCache()


def _reset_since(ctx: ToolContext) -> int | None:
    """The gameweek whose deadline has passed since the stored counts were read. FPL resets them at each one."""
    with ctx.open_conn() as db:
        season = ctx.season_id or current_season_id(db)
        started = started_gameweek(db, season, ctx.now)
        row = db.execute("select max(updated_at) as read_at from players where season_id = %s", [season]).fetchone()
    if started is None or row is None or row["read_at"] is None or row["read_at"] >= started["deadline_time"]:
        return None
    return int(started["id"])


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del conn
    parsed = MarketArgs.model_validate(args.model_dump())
    notes = ["Price lists are pressure, not confirmed changes."]
    live: LiveMarket | None = None
    reset = _reset_since(ctx)
    if reset is not None:
        live = market_cache.get()
        if live is None:
            notes.append(
                f"These counts are from before the GW {reset} deadline, when FPL set them back to zero. "
                "Say they are out of date and cannot tell who moves tonight."
            )
    with ctx.open_conn() as db:
        payload = market_payload(db, live.players if live else None)
        as_of = live.read_at.isoformat() if live else lookup_as_of(db)
    keys = (parsed.kind,) if parsed.kind else ("top_in", "top_out", "risers", "fallers")
    data = {key: take(list(payload.get(key) or []), 5) for key in keys}
    return ok(
        {**data, "caveat": payload.get("caveat") or PRICE_PRESSURE_CAVEAT},
        as_of=as_of,
        data_version=ctx.data_version,
        notes=notes,
    )


get_market_movers = BoundTool(
    name="get_market_movers",
    description="Who is being transferred in or out, and who is flagged to rise or fall. Not a confirmed price change.",
    args_model=MarketArgs,
    handler=_run,
    timeout_s=TOOL_TIMEOUT_S,
    needs_conn=False,
    uses_web=True,
)
