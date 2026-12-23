"""Answers that keep going when their reader leaves.

A turn runs in its own task and its events are kept until it ends. Readers follow it, may leave, and can
come back to see it from the start. Only `stop` or a shutdown ends it early.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable

from fplcore.chat.events import ChatEvent, DoneEvent, ErrorEvent

logger = logging.getLogger("fplbud.chat")

STOPPED_MESSAGE = "You stopped this answer before it finished."
# Someone can press Stop while their question is still being saved. Remember it this long.
STOP_MEMORY_SECONDS = 60.0
STOP_WAIT_SECONDS = 5.0


class LiveTurn:
    def __init__(self, *, turn_id: int, thread_id: str, user_id: str, client_msg_id: str | None) -> None:
        self.turn_id = turn_id
        self.thread_id = thread_id
        self.user_id = user_id
        self.client_msg_id = client_msg_id
        self.task: asyncio.Task[None] | None = None
        self._events: list[ChatEvent] = []
        self._ended = False
        self._changed = asyncio.Event()

    def push(self, event: ChatEvent) -> None:
        self._events.append(event)
        self._wake()

    def end(self) -> None:
        self._ended = True
        self._wake()

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    async def follow(self) -> AsyncIterator[ChatEvent]:
        """Every event so far, then each new one."""
        seen = 0
        while True:
            changed = self._changed
            while seen < len(self._events):
                seen += 1
                yield self._events[seen - 1]
                changed = self._changed
            if self._ended:
                return
            await changed.wait()


class LiveTurns:
    def __init__(self) -> None:
        self._turns: dict[int, LiveTurn] = {}
        self._stopped: dict[tuple[str, str], float] = {}

    def get(self, turn_id: int, user_id: str) -> LiveTurn | None:
        live = self._turns.get(turn_id)
        return live if live is not None and live.user_id == user_id else None

    def start(self, live: LiveTurn, events: AsyncIterator[ChatEvent], close_unread: Callable[[], None]) -> None:
        async def run() -> None:
            try:
                async for event in events:
                    live.push(event)
            except asyncio.CancelledError:
                # events() has recorded the end of the turn. Tell anyone still reading, in any tab.
                live.push(ErrorEvent(code="STOPPED", message=STOPPED_MESSAGE, retryable=True))
                live.push(DoneEvent(turn_id=live.turn_id, status="error"))
            except Exception:
                logger.exception("chat turn could not be read turn=%s", live.turn_id)
                live.push(ErrorEvent(code="UNAVAILABLE", message="Chat is unavailable right now.", retryable=True))
                live.push(DoneEvent(turn_id=live.turn_id, status="error"))

        def ended(_task: asyncio.Task[None]) -> None:
            self._turns.pop(live.turn_id, None)
            live.end()
            close_unread()

        self._turns[live.turn_id] = live
        live.task = asyncio.create_task(run(), name="chat-turn")
        live.task.add_done_callback(ended)
        if live.client_msg_id and self._stopped.pop((live.user_id, live.client_msg_id), 0) > time.monotonic():
            live.task.cancel()

    async def stop(
        self,
        user_id: str,
        *,
        thread_id: str | None = None,
        turn_id: int | None = None,
        client_msg_id: str | None = None,
    ) -> bool:
        """Stop this user's answers, all of them or one, and wait until they are recorded as stopped."""
        wanted = {"thread_id": thread_id, "turn_id": turn_id, "client_msg_id": client_msg_id}
        wanted = {key: value for key, value in wanted.items() if value is not None}
        tasks = [
            live.task
            for live in self._turns.values()
            if live.user_id == user_id
            and live.task is not None
            and (not wanted or any(getattr(live, key) == value for key, value in wanted.items()))
        ]
        if not tasks:
            if client_msg_id:
                now = time.monotonic()
                self._stopped = {key: until for key, until in self._stopped.items() if until > now}
                self._stopped[(user_id, client_msg_id)] = now + STOP_MEMORY_SECONDS
            return False
        await self._cancel(tasks)
        return True

    def lost(self, turn_id: int) -> None:
        """Its slot is gone: another server stopped or closed this turn."""
        live = self._turns.get(turn_id)
        if live is not None and live.task is not None:
            live.task.cancel()

    async def aclose(self, wait_s: float) -> None:
        """Let running answers finish, then stop what is left."""
        tasks = [live.task for live in self._turns.values() if live.task is not None]
        if tasks and wait_s > 0:
            await asyncio.wait(tasks, timeout=wait_s)
        await self._cancel([task for task in tasks if not task.done()])

    async def _cancel(self, tasks: list[asyncio.Task[None]]) -> None:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=STOP_WAIT_SECONDS)
