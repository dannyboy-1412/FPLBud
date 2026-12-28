"""Live scores and points: the maths, and the tool around FPL's feed."""

import asyncio
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import httpx
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import CAPTAIN_ID, ENTRY_ID, FROZEN_NOW, SEASON, USER_ID, squad_ids
from psycopg.rows import dict_row

from api.chat.tools import live
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.client import FplClient, FplNotFoundError
from fplcore.models import LiveEvent, LiveFixture, LiveStats, PicksPayload
from fplcore.stats.live import match_rows, player_row, provisional_bonus, squad_live, team_state


def _fixture(home: int = 1, away: int = 2, *, bps: dict[int, int] | None = None, **values: Any) -> LiveFixture:
    stats = [{"identifier": "bps", "h": [{"element": key, "value": value} for key, value in (bps or {}).items()]}]
    base = {
        "id": home,
        "event": 8,
        "kickoff_time": "2026-10-24T14:00:00Z",
        "team_h": home,
        "team_a": away,
        "team_h_difficulty": 3,
        "team_a_difficulty": 3,
        "started": True,
        "stats": stats,
    }
    return LiveFixture.model_validate({**base, **values})


def _picks(ids: list[int], *, captain: int, cost: int = 0, chip: str | None = None, points: int = 0) -> PicksPayload:
    return PicksPayload.model_validate(
        {
            "active_chip": chip,
            "entry_history": {
                "event": 8,
                "points": points,
                "total_points": 500,
                "event_transfers": 0,
                "event_transfers_cost": cost,
                "value": 1000,
                "bank": 0,
            },
            "picks": [
                {
                    "element": player_id,
                    "position": place,
                    "multiplier": 0 if place > 11 else 2 if player_id == captain else 1,
                    "is_captain": player_id == captain,
                    "is_vice_captain": place == 2,
                }
                for place, player_id in enumerate(ids, start=1)
            ],
        }
    )


@pytest.mark.parametrize(
    ("bps", "bonus"),
    [
        ({1: 40, 2: 30, 3: 20, 4: 10}, {1: 3, 2: 2, 3: 1}),
        ({1: 40, 2: 40, 3: 20, 4: 10}, {1: 3, 2: 3, 3: 1}),
        ({1: 40, 2: 30, 3: 30, 4: 10}, {1: 3, 2: 2, 3: 2}),
        ({1: 40, 2: 30, 3: 20, 4: 20}, {1: 3, 2: 2, 3: 1, 4: 1}),
        ({1: 40, 2: 40, 3: 40, 4: 10}, {1: 3, 2: 3, 3: 3}),
        ({1: 0, 2: -3}, {}),
    ],
)
def test_bonus_follows_fpls_rule_for_ties(bps: dict[int, int], bonus: dict[int, int]) -> None:
    assert provisional_bonus(_fixture(bps=bps)) == bonus


def test_bonus_is_not_added_before_kick_off_or_twice() -> None:
    assert provisional_bonus(_fixture(bps={1: 40}, started=False)) == {}
    confirmed = _fixture(bps={1: 40})
    confirmed.stats.extend(
        LiveFixture.model_validate(
            {**confirmed.model_dump(), "stats": [{"identifier": "bonus", "h": [{"element": 1, "value": 3}]}]}
        ).stats
    )
    assert provisional_bonus(confirmed) == {}


def test_a_club_with_two_matches_is_not_finished_after_one() -> None:
    first = _fixture(1, 2, finished_provisional=True)
    second = _fixture(3, 1, started=False)
    assert team_state(1, [first, second]) == "to_play"
    assert team_state(2, [first, second]) == "finished"
    assert team_state(9, [first, second]) == "no_match"


def test_scores_are_given_from_both_sides() -> None:
    row = match_rows([_fixture(team_h_score=2, team_a_score=0, minutes=60)], {1: "ARS", 2: "CHE"}, FROZEN_NOW)[0]
    assert (row["score"], row["for_away_side"]["score"], row["minute"]) == ("2-0", "0-2", 60)


def test_squad_points_count_the_captain_twice_and_leave_out_the_bench() -> None:
    ids = list(range(1, 16))
    fixtures = [_fixture(1, 2, finished_provisional=True), _fixture(3, 4, started=False)]
    rows = {
        player_id: player_row(
            {"id": player_id, "web_name": f"P{player_id}", "team_id": 3 if player_id == 5 else 1, "team_short": "ARS"},
            LiveStats(minutes=0 if player_id in (4, 5) else 90, total_points=0 if player_id in (4, 5) else 2),
            fixtures,
            {1: 3},
        )
        for player_id in ids
    }
    squad = squad_live(_picks(ids, captain=1, cost=4), rows, confirmed=False)
    # Captain (2 + 3 bonus) x 2, eight others on 2, two on 0.
    assert squad["points"] == 26
    assert squad["points_after_transfer_cost"] == 22
    assert squad["starters"][0]["counts_as"] == 10
    assert squad["still_to_play"] == 1
    assert squad["did_not_play"] == ["P4"]
    assert len(squad["bench"]) == 4
    # Once FPL confirms the gameweek its own total wins, because it includes automatic subs.
    assert squad_live(_picks(ids, captain=1, points=31), rows, confirmed=True)["points"] == 31


# ---------- the tool ----------


@contextmanager
def _open() -> Iterator[Any]:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        yield conn


class FakeFpl:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down = False
        self.picks_down = False

    async def __aenter__(self) -> "FakeFpl":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def event_live(self, event: int) -> LiveEvent:
        self.calls.append(f"live {event}")
        if self.down:
            raise httpx.ConnectError("down")
        return LiveEvent.model_validate(
            {"elements": [{"id": pid, "stats": {"minutes": 90, "total_points": 2}} for pid in squad_ids()]}
        )

    async def event_fixtures(self, event: int) -> list[LiveFixture]:
        self.calls.append(f"fixtures {event}")
        return [_fixture(1, 3, bps={CAPTAIN_ID: 40}, team_h_score=1, team_a_score=1, minutes=70)]

    async def entry_picks(self, entry_id: int, event: int) -> PicksPayload:
        self.calls.append(f"picks {entry_id} {event}")
        if self.picks_down:
            raise FplNotFoundError("no picks")
        return _picks(squad_ids(), captain=squad_ids()[0])


@pytest.fixture(scope="module")
def world() -> None:
    load_world()


def _forget() -> None:
    live.feed_cache.clear()
    live.picks_outage.clear()


@pytest.fixture
def fpl(world: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeFpl]:
    fake = FakeFpl()
    monkeypatch.setattr(live, "client_factory", lambda _settings: fake)
    _forget()
    yield fake
    _forget()


def _ctx(user: str = USER_ID, *, has_team: bool = True) -> ToolContext:
    return ToolContext(
        user_id=user,
        entry_id=ENTRY_ID if has_team else None,
        season_id=SEASON,
        weights={},
        snapshot_id=None,
        data_version=1,
        now=FROZEN_NOW,
        has_team=has_team,
        open_conn=_open,
    )


def _ask(ctx: ToolContext, ids: list[int] | None = None) -> ToolResult:
    return live._run(ctx, live.LiveArgs(player_ids=ids), None)


@pytest.mark.db
def test_the_users_own_team_is_read_live(fpl: FakeFpl) -> None:
    result = _ask(_ctx())
    assert result.ok and result.data is not None, result.error
    assert result.data["gw"] == 8
    assert result.data["status"] == "in_progress"
    assert f"picks {ENTRY_ID} 8" in fpl.calls
    assert len(result.data["my_team"]["starters"]) == 11
    assert any("can still change" in note for note in result.notes)


@pytest.mark.db
def test_the_feed_is_shared_for_a_minute(fpl: FakeFpl) -> None:
    _ask(_ctx())
    _ask(_ctx())
    assert fpl.calls.count("live 8") == 1


@pytest.mark.db
def test_a_user_without_a_team_still_gets_scores_and_players(fpl: FakeFpl) -> None:
    result = _ask(_ctx(has_team=False), [CAPTAIN_ID, 999_999])
    assert result.ok and result.data is not None
    assert "my_team" not in result.data
    assert [row["id"] for row in result.data["players"]] == [CAPTAIN_ID]
    assert result.data["players"][0]["points"] == 5
    assert not any(call.startswith("picks") for call in fpl.calls)


@pytest.mark.db
def test_missing_picks_are_admitted_and_a_dead_feed_is_a_failure(fpl: FakeFpl) -> None:
    fpl.picks_down = True
    result = _ask(_ctx())
    assert result.ok and result.data is not None
    assert "my_team" not in result.data
    assert any("could not be read" in note for note in result.notes)
    live.feed_cache.clear()
    fpl.down = True
    down = _ask(_ctx())
    assert not down.ok and down.error is not None
    assert down.error.code == "UNAVAILABLE"
    assert "Do not guess" in (down.error.hint or "")


# ---------- when FPL is slow or down ----------


class SlowFpl(FakeFpl):
    """Answers only once told to."""

    def __init__(self) -> None:
        super().__init__()
        self.answer = threading.Event()
        self.picks_slow = False

    async def _wait(self) -> None:
        while not self.answer.is_set():
            await asyncio.sleep(0.01)

    async def event_live(self, event: int) -> LiveEvent:
        feed = await super().event_live(event)
        await self._wait()
        return feed

    async def entry_picks(self, entry_id: int, event: int) -> PicksPayload:
        picks = await super().entry_picks(entry_id, event)
        if self.picks_slow:
            await asyncio.sleep(30)
        return picks


@pytest.fixture
def slow_fpl(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowFpl]:
    fake = SlowFpl()
    monkeypatch.setattr(live, "client_factory", lambda _settings: fake)
    _forget()
    yield fake
    fake.answer.set()
    _forget()


def _all_at_once[T](count: int, work: Callable[[], T]) -> tuple[list[T], float]:
    """Run work in count threads that start together. Returns what they got and how long it took."""
    gate = threading.Barrier(count)

    def one() -> T:
        gate.wait(5)
        return work()

    began = time.monotonic()
    with ThreadPoolExecutor(count) as pool:
        results = [future.result() for future in [pool.submit(one) for _ in range(count)]]
    return results, time.monotonic() - began


def _feed_or_fault() -> live.Feed | str:
    try:
        return live.feed_cache.get(8)
    except live.FEED_FAULTS as exc:
        return type(exc).__name__


def test_callers_at_the_same_moment_share_one_read(slow_fpl: SlowFpl) -> None:
    threading.Timer(0.3, slow_fpl.answer.set).start()
    feeds, _ = _all_at_once(8, _feed_or_fault)
    assert isinstance(feeds[0], live.Feed)
    assert all(feed is feeds[0] for feed in feeds)
    assert slow_fpl.calls.count("live 8") == 1


def test_a_slow_fpl_is_waited_for_once_and_then_remembered(
    slow_fpl: SlowFpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "FEED_LIMIT_S", 0.5)
    faults, took = _all_at_once(8, _feed_or_fault)
    assert faults == ["TimeoutError"] * 8
    assert took < 2, "everyone waits for the same read, not one behind another"
    began = time.monotonic()
    assert _feed_or_fault() == "TimeoutError"
    assert time.monotonic() - began < 0.3
    assert slow_fpl.calls.count("live 8") == 1
    # FPL is back, and it is asked again once the outage is old enough.
    slow_fpl.answer.set()
    assert _feed_or_fault() == "TimeoutError"
    monkeypatch.setattr(live, "RETRY_SECONDS", 0.0)
    assert isinstance(_feed_or_fault(), live.Feed)
    assert slow_fpl.calls.count("live 8") == 2


def test_a_late_caller_waits_only_for_what_is_left_of_the_read(
    slow_fpl: SlowFpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "FEED_LIMIT_S", 1.5)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(_feed_or_fault)
        time.sleep(1.0)
        began = time.monotonic()
        assert _feed_or_fault() == "TimeoutError"
        assert time.monotonic() - began < 1.0
        assert first.result() == "TimeoutError"
    assert slow_fpl.calls.count("live 8") == 1


def test_a_reply_that_trickles_in_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            while True:
                yield b" "
                await asyncio.sleep(0.02)

    transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=Trickle()))
    monkeypatch.setattr(live, "client_factory", lambda settings: FplClient(settings, transport=transport))
    monkeypatch.setattr(live, "FEED_LIMIT_S", 0.5)
    _forget()
    began = time.monotonic()
    assert _feed_or_fault() == "TimeoutError"
    assert time.monotonic() - began < 2
    _forget()


def test_a_stuck_address_lookup_does_not_hold_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def stuck(*_args: Any, **_kwargs: Any) -> Any:
        release.wait(10)
        raise socket.gaierror("stuck")

    monkeypatch.setattr(live, "client_factory", FplClient)
    monkeypatch.setattr(live, "FEED_LIMIT_S", 1.0)
    monkeypatch.setattr(socket, "getaddrinfo", stuck)
    _forget()
    began = time.monotonic()
    try:
        assert _feed_or_fault() == "TimeoutError"
        assert time.monotonic() - began < 3
    finally:
        release.set()
        _forget()


def test_slow_picks_are_given_up_on_and_not_asked_for_again(
    slow_fpl: SlowFpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "PICKS_LIMIT_S", 0.3)
    slow_fpl.picks_slow = True
    began = time.monotonic()
    assert [live._picks(entry, 8) for entry in (1, 2, 3)] == [None] * 3
    assert time.monotonic() - began < 2
    assert slow_fpl.calls == ["picks 1 8"]
    slow_fpl.picks_slow = False
    monkeypatch.setattr(live, "RETRY_SECONDS", 0.0)
    live.picks_outage.seen()
    assert live._picks(2, 8) is not None


def test_one_managers_missing_picks_do_not_hide_everyone_elses(slow_fpl: SlowFpl) -> None:
    slow_fpl.picks_down = True
    assert live._picks(1, 8) is None
    slow_fpl.picks_down = False
    assert live._picks(2, 8) is not None


@pytest.mark.db
def test_everyone_is_told_scores_are_unavailable_in_an_outage(
    world: None, slow_fpl: SlowFpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "FEED_LIMIT_S", 1.5)
    results, took = _all_at_once(6, lambda: _ask(_ctx()))
    assert took < 5
    for result in [*results, _ask(_ctx())]:
        assert not result.ok and result.error is not None
        assert result.error.code == "UNAVAILABLE"
        assert "Do not guess" in (result.error.hint or "")
    assert slow_fpl.calls.count("live 8") == 1
    assert not any(call.startswith("picks") for call in slow_fpl.calls)


@pytest.mark.db
def test_everyone_gets_scores_from_one_read_when_fpl_is_well(world: None, slow_fpl: SlowFpl) -> None:
    threading.Timer(0.5, slow_fpl.answer.set).start()
    results, _ = _all_at_once(6, lambda: _ask(_ctx()))
    for result in results:
        assert result.ok and result.data is not None, result.error
        assert result.data["matches"] and len(result.data["my_team"]["starters"]) == 11
    assert slow_fpl.calls.count("live 8") == 1
