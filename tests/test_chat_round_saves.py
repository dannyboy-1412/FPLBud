"""Saving a round never holds up the next model call, and is over before the turn is closed."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from api.chat import runtime as runtime_mod
from api.chat.runtime import RoundSaver
from fplcore.chat.cache import TurnCache
from fplcore.chat.types import Message


def _round(name: str) -> tuple[Message, list[Message]]:
    return Message(role="assistant", content=name), []


async def test_rounds_are_saved_in_order_without_being_waited_for() -> None:
    saved: list[str] = []
    gate = asyncio.Event()

    async def save(assistant: Message, _results: list[Message]) -> None:
        if assistant.content == "first":
            await gate.wait()
        saved.append(assistant.content)

    saver = RoundSaver(save)
    saver.add(*_round("first"))
    saver.add(*_round("second"))
    await asyncio.sleep(0)
    assert saved == []
    gate.set()
    await saver.finish()
    assert saved == ["first", "second"]


async def test_a_round_that_fails_to_save_is_tried_again_before_the_next() -> None:
    saved: list[str] = []
    down = True

    async def save(assistant: Message, _results: list[Message]) -> None:
        if down:
            raise RuntimeError("database away")
        saved.append(assistant.content)

    saver = RoundSaver(save)
    saver.add(*_round("first"))
    await saver.finish()
    assert [assistant.content for assistant, _ in saver.unsaved] == ["first"]
    down = False
    saver.add(*_round("second"))
    await saver.finish()
    assert saved == ["first", "second"]
    assert saver.unsaved == []


async def test_a_stuck_save_does_not_keep_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime_mod, "SAVE_WAIT_SECONDS", 0.05)

    async def save(*_: Any) -> None:
        await asyncio.Event().wait()

    saver = RoundSaver(save)
    saver.add(*_round("first"))
    await asyncio.wait_for(saver.finish(), timeout=2)
    assert len(saver.unsaved) == 1


async def test_the_turn_is_closed_after_its_rounds_are_saved() -> None:
    order: list[str] = []

    async def save(assistant: Message, _results: list[Message]) -> None:
        await asyncio.sleep(0.05)
        order.append(assistant.content)

    runtime = runtime_mod.ChatRuntime.__new__(runtime_mod.ChatRuntime)
    runtime._closing = set()
    prepared = runtime_mod.Prepared(
        kind="start", thread_id="t", user_id="u", turn_id=1, user_message_id=1, turns_left=None, limits=None,  # type: ignore[arg-type]
    )
    prepared.saver = RoundSaver(save)
    prepared.saver.add(*_round("round"))
    await runtime._settle(lambda _prepared, word: order.append(word), prepared, "closed")
    assert order == ["round", "closed"]


def test_lookups_in_one_round_share_one_league_read() -> None:
    cache = TurnCache()
    loads: list[int] = []
    gate = threading.Barrier(4)

    def load() -> object:
        loads.append(1)
        return object()

    seen: list[object] = []

    def look() -> None:
        gate.wait(5)
        seen.append(cache.board("2026/27", load))

    threads = [threading.Thread(target=look) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(loads) == 1 and len(set(map(id, seen))) == 1
