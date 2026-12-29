"""A turn ends by hard_stop_s whatever hangs, and what goes out is whole and grounded."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from fplcore.chat.events import MessageDelta, ToolEnd
from fplcore.chat.guard import GroundingFinaliser
from fplcore.chat.loop import LoopFailed, LoopFinished, run_turn
from fplcore.chat.prompt import ContextView
from fplcore.chat.registry import BoundTool, ToolRegistry, null_connection
from fplcore.chat.testing import ScriptedLlm, text_turn, tool_turn
from fplcore.chat.types import ChatCfg, Message, ModelTurn, ToolContext, ToolResult

HARD_STOP_S = 0.6
# Windows timers tick about every 16 ms, and a busy test machine adds more.
SLACK_S = 0.4


class _Any(BaseModel):
    model_config = ConfigDict(extra="allow")


class _HangingLlm(ScriptedLlm):
    """Plays its script, then streams half a sentence and never finishes."""

    def __init__(self, turns: list[ModelTurn]) -> None:
        super().__init__(turns)
        self.hung = 0
        self.cancelled = 0

    async def stream(self, messages: list[Message], **kwargs: Any) -> ModelTurn:
        if self.turns:
            return await super().stream(messages, **kwargs)
        self.hung += 1
        if kwargs.get("on_text"):
            kwargs["on_text"]("Half an ans")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        raise AssertionError("unreachable")


@pytest.fixture
def release() -> threading.Event:
    """Set at the end of a test to let the hung tool's worker thread go. The event loop waits for it."""
    return threading.Event()


def _tool(name: str, wait_for: threading.Event | None = None) -> BoundTool:
    def handler(ctx: ToolContext, args: BaseModel, conn: object) -> ToolResult:
        if wait_for is not None:
            wait_for.wait(10)
        return ToolResult(ok=True, data={"captain": {"id": 7, "name": "Isak"}, "price_m": 8.1})

    return BoundTool(name, name, _Any, handler, timeout_s=30)


def _run(llm: Any, *tools: BoundTool, finaliser: Any = None, on_round: Any = None, **cfg: Any) -> AsyncIterator[object]:
    return run_turn(
        [Message(role="user", content="Suggest transfers")],
        llm=llm,
        tools=ToolRegistry(list(tools), open_conn=null_connection),
        cfg=ChatCfg(**{"hard_stop_s": HARD_STOP_S, **cfg}),
        ctx=ToolContext(
            user_id="u", entry_id=1, season_id="2026/27", weights={}, snapshot_id=1, data_version=1,
            now=datetime(2026, 12, 22, tzinfo=UTC), has_team=True,
        ),
        context=ContextView(decision_gw=17, names={7: "Isak"}),
        finaliser=finaliser or GroundingFinaliser(),
        on_round=on_round,
    )


async def _events(turn: AsyncIterator[object]) -> list[object]:
    started = monotonic()
    events = [event async for event in turn]
    assert monotonic() - started < HARD_STOP_S + SLACK_S
    return events


async def _finished(turn: AsyncIterator[object]) -> LoopFinished:
    last = (await _events(turn))[-1]
    assert isinstance(last, LoopFinished), last
    return last


def _is_fallback(done: LoopFinished) -> bool:
    return done.grounding == "fallback" and "Captain Isak." in done.text and "Half an ans" not in done.text


async def test_a_hung_model_with_no_lookups_says_it_took_too_long(caplog: pytest.LogCaptureFixture) -> None:
    llm = _HangingLlm([])
    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        events = await _events(_run(llm))
    failed = events[-1]
    assert isinstance(failed, LoopFailed)
    assert (failed.code, failed.retryable) == ("TIMEOUT", True)
    assert "too long" in failed.message
    assert failed.usage.output_tokens == 0
    assert llm.cancelled == 1
    assert "hard stop" in caplog.text and "model call" in caplog.text


async def test_a_hung_model_after_good_lookups_falls_back_to_them() -> None:
    llm = _HangingLlm([tool_turn(("a", "get_player", {}))])
    assert _is_fallback(await _finished(_run(llm, _tool("get_player"))))
    assert llm.hung == 1  # No repair call for a draft that does not exist.


async def test_a_model_that_never_stops_talking_is_cut_too() -> None:
    class Chatty(ScriptedLlm):
        async def stream(self, messages: list[Message], **kwargs: Any) -> ModelTurn:
            while True:
                kwargs["on_text"]("and ")
                await asyncio.sleep(0)

    assert isinstance((await _events(_run(Chatty([]))))[-1], LoopFailed)


async def test_a_hung_review_sends_the_held_draft() -> None:
    llm = _HangingLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Buy [[p:7|Alexander Isak]] for £8.1m.")])
    done = await _finished(_run(llm, _tool("evaluate_transfers"), _tool("search_news")))
    # The name is corrected, which shows the draft went through the check.
    assert done.text == "Buy [[p:7|Isak]] for £8.1m."
    assert done.grounding == "ok"
    assert llm.hung == 1


async def test_a_held_draft_with_a_made_up_price_is_not_sent() -> None:
    llm = _HangingLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Buy [[p:7|Isak]] for £9.9m.")])
    done = await _finished(_run(llm, _tool("evaluate_transfers"), _tool("search_news")))
    assert _is_fallback(done)
    assert "9.9" not in done.text
    assert llm.hung == llm.cancelled == 2  # The review, then the repair.


async def test_a_hung_tool_does_not_lose_the_one_that_finished(
    release: threading.Event, caplog: pytest.LogCaptureFixture
) -> None:
    saved: list[object] = []

    async def on_round(assistant: Message, results: list[Message]) -> None:
        saved.append(assistant)

    llm = _HangingLlm([tool_turn(("a", "get_player", {}), ("b", "search_news", {}))])
    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        events = await _events(
            _run(llm, _tool("get_player"), _tool("search_news", release), on_round=on_round)
        )
    release.set()
    assert {event.call_id: event.ok for event in events if isinstance(event, ToolEnd)} == {"a": True, "b": False}
    done = events[-1]
    assert isinstance(done, LoopFinished) and _is_fallback(done)
    assert [used["name"] for used in done.tools_used] == ["get_player"]
    assert "search_news" in caplog.text and "get_player" not in caplog.text
    assert saved == [] and llm.hung == 0


async def test_a_hung_tool_alone_is_a_timeout(release: threading.Event) -> None:
    events = await _events(_run(ScriptedLlm([tool_turn(("b", "search_news", {}))]), _tool("search_news", release)))
    release.set()
    assert isinstance(events[-1], LoopFailed) and events[-1].code == "TIMEOUT"


async def test_a_hung_save_does_not_hold_the_answer() -> None:
    async def on_round(assistant: Message, results: list[Message]) -> None:
        await asyncio.Event().wait()

    llm = ScriptedLlm([tool_turn(("a", "get_player", {})), text_turn("Never asked for.")])
    assert _is_fallback(await _finished(_run(llm, _tool("get_player"), on_round=on_round)))


async def test_a_hung_finaliser_falls_back() -> None:
    class Hung:
        async def finalise(self, draft: str, **kwargs: Any) -> Any:
            await asyncio.Event().wait()

    llm = ScriptedLlm([tool_turn(("a", "get_player", {})), text_turn("Captain him.")])
    done = await _finished(_run(llm, _tool("get_player"), finaliser=Hung()))
    assert _is_fallback(done)
    assert done.flags == [{"check": "finaliser", "detail": "timed out"}]


async def test_work_that_ignores_being_cancelled_is_left_behind() -> None:
    letting_go = asyncio.Event()

    class Stubborn(ScriptedLlm):
        async def stream(self, messages: list[Message], **kwargs: Any) -> ModelTurn:
            while not letting_go.is_set():
                try:
                    await letting_go.wait()
                except asyncio.CancelledError:
                    pass
            return text_turn("Too late.")

    events = await _events(_run(Stubborn([])))
    letting_go.set()
    assert isinstance(events[-1], LoopFailed)


async def test_a_hung_forced_answer_falls_back() -> None:
    llm = _HangingLlm([tool_turn(("a", "get_player", {}))])
    assert _is_fallback(await _finished(_run(llm, _tool("get_player"), max_rounds=1)))


def _hung_model(release: threading.Event) -> AsyncIterator[object]:
    return _run(_HangingLlm([]), hard_stop_s=30)


def _hung_tool(release: threading.Event) -> AsyncIterator[object]:
    return _run(ScriptedLlm([tool_turn(("a", "get_player", {}))]), _tool("get_player", release), hard_stop_s=30)


def _hung_repair(release: threading.Event) -> AsyncIterator[object]:
    return _run(_HangingLlm([text_turn("He costs £9.9m.")]), hard_stop_s=30)


@pytest.mark.parametrize("start", [_hung_model, _hung_tool, _hung_repair])
async def test_closing_the_tab_is_a_cancel_not_a_timeout(
    start: Callable[[threading.Event], AsyncIterator[object]], release: threading.Event
) -> None:
    seen: list[object] = []

    async def read() -> None:
        async for event in start(release):
            seen.append(event)

    task = asyncio.create_task(read())
    await asyncio.sleep(0.1)
    task.cancel()
    started = monotonic()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    assert monotonic() - started < SLACK_S
    assert not any(isinstance(event, LoopFailed | LoopFinished) for event in seen)


async def test_a_reply_that_finished_while_the_reader_was_slow_is_still_sent() -> None:
    last: object = None
    async for event in _run(ScriptedLlm([text_turn("Roll the transfer.")]), hard_stop_s=0.2):
        if isinstance(event, MessageDelta):
            await asyncio.sleep(0.3)
        last = event
    assert isinstance(last, LoopFinished)
    assert (last.text, last.grounding) == ("Roll the transfer.", "ok")


async def test_a_normal_turn_is_unaffected(caplog: pytest.LogCaptureFixture) -> None:
    rounds: list[int] = []

    async def on_round(assistant: Message, results: list[Message]) -> None:
        rounds.append(len(results))

    llm = ScriptedLlm([tool_turn(("a", "get_player", {})), text_turn("[[p:7|Isak]] costs £8.1m.")])
    done = await _finished(_run(llm, _tool("get_player"), on_round=on_round))
    assert (done.text, done.grounding, done.rounds) == ("[[p:7|Isak]] costs £8.1m.", "ok", 2)
    assert rounds == [1]
    assert "hard stop" not in caplog.text
