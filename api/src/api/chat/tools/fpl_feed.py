"""Asking FPL for figures while a user waits.

Everyone who wants the same figures shares one read of them. A read has a limit on its whole length, and a
failed one is remembered for a while, so a slow or dead FPL is not asked again by each caller.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Hashable
from concurrent.futures import Future
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from fplcore.client import FplClient, FplNotFoundError
from fplcore.settings import Settings, get_settings

logger = logging.getLogger("fplbud.chat")

REQUEST_TIMEOUT_S = 6.0
# For a tool that asks FPL.
TOOL_TIMEOUT_S = 25.0
FEED_FAULTS = (httpx.HTTPError, FplNotFoundError, ValidationError, ValueError, RuntimeError, TimeoutError)

ClientFactory = Callable[[Settings], FplClient]
client_factory: ClientFactory = FplClient


class StillReadingError(RuntimeError):
    """Someone else's read is going on, and these figures are not worth waiting for."""


def ask_fpl[T](limit_s: float, work: Callable[[FplClient], Awaitable[T]]) -> T:
    """What FPL says, for one caller. Raises one of FEED_FAULTS, at the latest after limit_s, retries included."""
    return _in_thread(limit_s, work).result(limit_s)


def _in_thread[T](limit_s: float, work: Callable[[FplClient], Awaitable[T]]) -> Future[T]:
    """Ask FPL in a thread of its own, giving up after limit_s.

    The client's own timeout restarts with every chunk, so it does not limit a reply that trickles in. A stuck
    address lookup cannot be cancelled, and asyncio.run waits for it. With a future the caller can stop
    waiting on time even then.
    """
    answer: Future[T] = Future()

    async def ask() -> T:
        settings = get_settings().model_copy(update={"fpl_request_timeout_seconds": REQUEST_TIMEOUT_S})
        async with client_factory(settings) as client:
            return await asyncio.wait_for(work(client), limit_s)

    def read() -> None:
        try:
            result = asyncio.run(ask())
        except BaseException as exc:
            answer.set_exception(exc)
        else:
            answer.set_result(result)

    threading.Thread(target=read, name="chat-fpl-read", daemon=True).start()
    return answer


@dataclass
class _Read[T]:
    about: tuple[Hashable, ...]
    answer: Future[T]
    deadline: float
    # Until then this read answers everyone, whether it worked, failed or is still going on.
    counts_until: float


class SharedRead[T]:
    """The latest read of one FPL feed, good or failed."""

    def __init__(
        self,
        read: Callable[..., Awaitable[T]],
        *,
        limit_s: float,
        keep_s: float,
        retry_s: float,
        wait_for_others: bool,
    ) -> None:
        """read gets the client and whatever get() was given.

        limit_s is the longest a read may take, keep_s how long a good one is used, and retry_s how long a
        failed one is remembered. With wait_for_others off, a caller who finds a read going on gets
        StillReadingError at once.
        """
        self.limit_s = limit_s
        self.keep_s = keep_s
        self.retry_s = retry_s
        self._ask = read
        self._wait_for_others = wait_for_others
        # Held only to look at the latest read, never while asking FPL.
        self._lock = threading.Lock()
        self._latest: _Read[T] | None = None

    def get(self, *about: Hashable) -> T:
        """The figures. Raises one of FEED_FAULTS when they cannot be had now."""
        with self._lock:
            now = time.monotonic()
            read, found = self._latest, True
            if read is None or read.about != about or now >= read.counts_until:
                read, found = self._start(about, now), False
                self._latest = read
        if found and not self._wait_for_others and not read.answer.done():
            raise StillReadingError
        return read.answer.result(timeout=max(read.deadline - now, 0.0))

    def clear(self) -> None:
        with self._lock:
            self._latest = None

    def _start(self, about: tuple[Hashable, ...], now: float) -> _Read[T]:
        deadline = now + self.limit_s
        answer = _in_thread(self.limit_s, lambda client: self._ask(client, *about))
        # A read stuck past its deadline has failed for everyone, even if it never ends.
        read = _Read(about, answer, deadline, counts_until=deadline + self.retry_s)

        def ended(_answer: Future[T]) -> None:
            fault = answer.exception()
            at = time.monotonic()
            if fault is None:
                read.counts_until = at + self.keep_s
            else:
                read.counts_until = min(at, deadline) + self.retry_s
                logger.warning("chat fpl read failed: %s %s", self._ask.__name__, type(fault).__name__)

        answer.add_done_callback(ended)
        return read
