"""Reads of FPL shared between users, and what happens when FPL is slow or down."""

import asyncio
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from api.chat.tools import fpl_feed
from api.chat.tools.fpl_feed import FEED_FAULTS, SharedRead
from fplcore.client import FplClient
from fplcore.settings import Settings


class NoClient:
    async def __aenter__(self) -> "NoClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class Fpl:
    """Answers only once told to, and records what it was asked."""

    def __init__(self) -> None:
        self.asked: list[int] = []
        self.started = threading.Event()
        self.answer = threading.Event()
        self.fault: Exception | None = None

    async def read(self, _client: Any, gameweek: int) -> object:
        self.asked.append(gameweek)
        self.started.set()
        while not self.answer.is_set():
            await asyncio.sleep(0.01)
        if self.fault:
            raise self.fault
        return object()


@pytest.fixture
def fpl(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fpl]:
    fake = Fpl()
    monkeypatch.setattr(fpl_feed, "client_factory", lambda _settings: NoClient())
    yield fake
    fake.answer.set()


def _shared(read: Callable[..., Any], *, wait: bool = True, limit_s: float = 5.0) -> SharedRead[Any]:
    return SharedRead(read, limit_s=limit_s, keep_s=60.0, retry_s=60.0, wait_for_others=wait)


def _get(shared: SharedRead[Any], *about: int) -> Any:
    """The figures, or the name of the fault."""
    try:
        return shared.get(*about)
    except FEED_FAULTS as exc:
        return type(exc).__name__


def test_callers_at_the_same_moment_share_one_read(fpl: Fpl, all_at_once: Any) -> None:
    shared = _shared(fpl.read)
    threading.Timer(0.3, fpl.answer.set).start()
    results, _ = all_at_once(8, lambda: _get(shared, 8))
    assert not isinstance(results[0], str)
    assert all(result is results[0] for result in results) and shared.get(8) is results[0]
    assert fpl.asked == [8]


def test_a_read_of_something_else_is_not_shared(fpl: Fpl) -> None:
    fpl.answer.set()
    shared = _shared(fpl.read)
    assert shared.get(8) is not shared.get(9)
    assert fpl.asked == [8, 9]


def test_a_good_read_is_used_until_it_is_old(fpl: Fpl) -> None:
    fpl.answer.set()
    shared = _shared(fpl.read)
    shared.keep_s = 0.3
    first = shared.get(8)
    assert shared.get(8) is first
    time.sleep(0.4)
    assert shared.get(8) is not first


def test_a_slow_fpl_is_waited_for_once_and_then_remembered(fpl: Fpl, all_at_once: Any) -> None:
    shared = _shared(fpl.read, limit_s=0.5)
    shared.retry_s = 1.5
    faults, took = all_at_once(8, lambda: _get(shared, 8))
    assert faults == ["TimeoutError"] * 8
    assert took < 1.5, "everyone waits for the same read, not one behind another"
    # FPL is back, and it is asked again once the outage is old enough.
    fpl.answer.set()
    assert _get(shared, 8) == "TimeoutError" and fpl.asked == [8]
    time.sleep(1.6)
    assert not isinstance(_get(shared, 8), str) and fpl.asked == [8, 8]


def test_a_failure_is_logged_once_however_many_callers_get_it(fpl: Fpl, caplog: pytest.LogCaptureFixture) -> None:
    fpl.fault = httpx.ConnectError("down")
    fpl.answer.set()
    shared = _shared(fpl.read)
    assert [_get(shared, 8) for _ in range(4)] == ["ConnectError"] * 4
    assert fpl.asked == [8]
    assert caplog.text.count("chat fpl read failed") == 1


def test_a_late_caller_waits_only_for_what_is_left_of_the_read(fpl: Fpl) -> None:
    shared = _shared(fpl.read, limit_s=1.5)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(_get, shared, 8)
        time.sleep(1.0)
        began = time.monotonic()
        assert _get(shared, 8) == "TimeoutError"
        assert time.monotonic() - began < 1.0
        assert first.result() == "TimeoutError"
    assert fpl.asked == [8]


def test_nobody_waits_for_a_read_that_is_not_worth_it(fpl: Fpl) -> None:
    shared = _shared(fpl.read, wait=False)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(_get, shared, 8)
        assert fpl.started.wait(5)
        began = time.monotonic()
        assert [_get(shared, 8) for _ in range(5)] == ["StillReadingError"] * 5
        assert time.monotonic() - began < 0.5
        fpl.answer.set()
        assert first.result() is shared.get(8)
    assert fpl.asked == [8]


def test_a_read_for_one_caller_has_a_limit_too(fpl: Fpl) -> None:
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        fpl_feed.ask_fpl(0.3, lambda client: fpl.read(client, 8))
    assert time.monotonic() - began < 2


async def _bootstrap(client: FplClient) -> Any:
    return await client.bootstrap_static(retries=1)


def test_a_reply_that_trickles_in_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            while True:
                yield b" "
                await asyncio.sleep(0.02)

    transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=Trickle()))
    monkeypatch.setattr(fpl_feed, "client_factory", lambda settings: FplClient(settings, transport=transport))
    began = time.monotonic()
    assert _get(_shared(_bootstrap, limit_s=0.5)) == "TimeoutError"
    assert time.monotonic() - began < 2


@pytest.mark.parametrize("wait", [True, False])
def test_a_stuck_address_lookup_does_not_hold_the_caller(monkeypatch: pytest.MonkeyPatch, wait: bool) -> None:
    release = threading.Event()

    def stuck(*_args: Any, **_kwargs: Any) -> Any:
        release.wait(10)
        raise socket.gaierror("stuck")

    monkeypatch.setattr(fpl_feed, "client_factory", FplClient)
    monkeypatch.setattr(socket, "getaddrinfo", stuck)
    began = time.monotonic()
    try:
        assert _get(_shared(_bootstrap, wait=wait, limit_s=1.0)) == "TimeoutError"
        assert time.monotonic() - began < 3
    finally:
        release.set()


def test_one_attempt_means_one_request() -> None:
    asked: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        raise httpx.ConnectTimeout("slow")

    async def read() -> None:
        async with FplClient(Settings(), transport=httpx.MockTransport(refuse)) as client:
            await client.bootstrap_static(retries=1)

    with pytest.raises(httpx.ConnectTimeout):
        asyncio.run(read())
    assert len(asked) == 1
