"""The copy of FPL's prices, counts and totals that a timer keeps for the chat."""

import asyncio
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import FROZEN_NOW, SEASON
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolClosed

from api import main
from api.chat.tools import fpl_feed, live_market
from fplcore.db import connection

POOL: Any = object()


class Fpl:
    def __init__(self) -> None:
        self.reads = 0
        self.gameweek = 8
        self.down = False

    async def __aenter__(self) -> "Fpl":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def bootstrap_static(self) -> Any:
        self.reads += 1
        if self.down:
            raise httpx.ConnectError("down")
        events = [SimpleNamespace(id=gw, is_current=gw == self.gameweek) for gw in (7, 8, 9)]
        return SimpleNamespace(events=events, elements=[])


@pytest.fixture
def fpl(monkeypatch: pytest.MonkeyPatch) -> Fpl:
    fake = Fpl()
    monkeypatch.setattr(fpl_feed, "client_factory", lambda _settings: fake)
    monkeypatch.setattr(live_market, "_latest", None)

    @contextmanager
    def no_database(_pool: object) -> Iterator[None]:
        yield None

    monkeypatch.setattr(live_market, "pooled_connection", no_database)
    _cover(monkeypatch, 8)
    return fake


def _cover(monkeypatch: pytest.MonkeyPatch, gameweek: int | None) -> None:
    monkeypatch.setattr(live_market, "_gameweek_to_cover", lambda _conn, _now: gameweek)


def _age(monkeypatch: pytest.MonkeyPatch, minutes: int) -> None:
    copy = live_market._latest
    assert copy is not None
    read_at = datetime.now(UTC) - timedelta(minutes=minutes)
    monkeypatch.setattr(live_market, "_latest", live_market.LiveMarket(copy.gameweek, copy.players, read_at))


def test_fpl_is_read_every_ten_minutes_and_never_by_a_question(fpl: Fpl, monkeypatch: pytest.MonkeyPatch) -> None:
    assert live_market.market_copy(8) is None and fpl.reads == 0
    live_market.refresh_if_due(POOL)
    live_market.refresh_if_due(POOL)
    first = live_market.market_copy(8)
    assert first is not None and live_market.market_copy(8) is first
    assert fpl.reads == 1
    _age(monkeypatch, 11)
    assert live_market.market_copy(8) is not None, "the old copy serves until the new one is in"
    live_market.refresh_if_due(POOL)
    assert fpl.reads == 2


def test_fpl_is_left_alone_while_the_stored_figures_are_complete(fpl: Fpl, monkeypatch: pytest.MonkeyPatch) -> None:
    _cover(monkeypatch, None)
    live_market.refresh_if_due(POOL)
    assert fpl.reads == 0


def test_an_outage_leaves_the_last_copy_for_half_an_hour(fpl: Fpl, monkeypatch: pytest.MonkeyPatch) -> None:
    live_market.refresh_if_due(POOL)
    fpl.down = True
    _age(monkeypatch, 29)
    live_market.refresh_if_due(POOL)
    assert fpl.reads == 2 and live_market.market_copy(8) is not None
    _age(monkeypatch, 31)
    assert live_market.market_copy(8) is None
    fpl.down = False
    live_market.refresh_if_due(POOL)
    assert live_market.market_copy(8) is not None


def test_a_copy_from_before_a_deadline_is_not_used_after_it(fpl: Fpl, monkeypatch: pytest.MonkeyPatch) -> None:
    live_market.refresh_if_due(POOL)
    _cover(monkeypatch, 9)
    assert live_market.market_copy(9) is None
    # FPL takes a while to move on, and until it does its counts are still the old ones.
    live_market.refresh_if_due(POOL)
    assert fpl.reads == 2 and live_market.market_copy(9) is None
    fpl.gameweek = 9
    live_market.refresh_if_due(POOL)
    assert live_market.market_copy(9) is not None and live_market.market_copy(8) is None


async def test_one_bad_check_does_not_stop_the_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    checks: list[int] = []

    def check(_pool: object) -> None:
        checks.append(1)
        if len(checks) == 1:
            raise psycopg.OperationalError("the database is away")

    monkeypatch.setattr(live_market, "refresh_if_due", check)
    monkeypatch.setattr(live_market, "CHECK_SECONDS", 0.01)
    timer = asyncio.create_task(live_market.refresh_loop(POOL))
    await asyncio.sleep(0.5)
    timer.cancel()
    assert len(checks) > 1


def test_a_check_that_outlives_the_server_does_not_reopen_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[object] = []
    monkeypatch.setattr(connection, "get_pool", lambda: opened.append(1))
    closed = ConnectionPool("", open=False)
    with pytest.raises(PoolClosed):
        live_market.refresh_if_due(closed)
    assert opened == []


async def test_the_server_starts_the_timer_and_stops_it_before_the_pool_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def loop(*_args: Any) -> None:
        seen.append("started")
        try:
            await asyncio.sleep(30)
        finally:
            seen.append("stopped")

    monkeypatch.setattr(main, "create_pool", lambda _settings: None)
    monkeypatch.setattr(main, "build_chat_runtime", lambda _settings, _pool: None)
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(sentry_dsn=""))
    monkeypatch.setattr(main, "setup_telemetry", lambda _service, _settings: None)
    monkeypatch.setattr(main, "close_pool", lambda: seen.append("pool closed"))
    monkeypatch.setattr(main, "poll_loop", loop)
    monkeypatch.setattr(main, "refresh_loop", loop)
    async with main.lifespan(SimpleNamespace(state=SimpleNamespace())):  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        assert seen == ["started", "started"]
    assert seen[2:] == ["stopped", "stopped", "pool closed"]


@pytest.mark.db
def test_only_a_running_gameweek_or_a_passed_deadline_needs_live_figures() -> None:
    load_world(os.environ["TEST_DATABASE_URL"])
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")

        def stored(*, finished: bool, read_at: datetime) -> int | None:
            conn.execute("update fixtures set finished = %s where season_id = %s and event = 8", [finished, SEASON])
            conn.execute("update players set updated_at = %s where season_id = %s", [read_at, SEASON])
            return live_market._gameweek_to_cover(conn, FROZEN_NOW)

        before, after = FROZEN_NOW - timedelta(days=9), FROZEN_NOW
        assert stored(finished=False, read_at=after) == 8
        assert stored(finished=True, read_at=before) == 8
        assert stored(finished=True, read_at=after) is None
        conn.rollback()
