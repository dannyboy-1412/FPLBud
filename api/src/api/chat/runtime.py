"""One turn: claim, stream, validate, persist. The database connection is never held across a model call."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from psycopg_pool import ConnectionPool

from api.chat.context import build_context
from api.chat.history import charts_from, prompt_messages, rows_for_round
from api.chat.live import LiveTurn, LiveTurns
from api.chat.mentions import add_clock, apply_mentions
from api.chat.tools import build_registry
from api.services import refresh_published_squad
from fplcore import constants
from fplcore.chat.cache import TurnCache, activate_cache, reset_cache
from fplcore.chat.events import (
    Chart,
    ChatEvent,
    Citation,
    DoneEvent,
    ErrorEvent,
    MemoryProposalEvent,
    MessageFinal,
    StatusEvent,
    ToolUse,
    TurnStart,
    UsageEvent,
)
from fplcore.chat.guard import GroundingFinaliser, input_check
from fplcore.chat.links import number_history, number_links, sanitise_question
from fplcore.chat.loop import LoopFailed, LoopFinished, run_turn
from fplcore.chat.model import OpenAICompatClient
from fplcore.chat.prompt import PROMPT_VERSION, RULES_VERSION
from fplcore.chat.registry import ToolRegistry
from fplcore.chat.titles import write_thread_title
from fplcore.chat.types import ChatCfg, Message, ToolContext, Usage
from fplcore.db import chat_repo, pooled_connection
from fplcore.limits import AccountLimits, account_limits
from fplcore.settings import Settings

logger = logging.getLogger("fplbud.chat")

OpenConn = Callable[[], AbstractContextManager[Any]]
BREAKER_WINDOW = 20
BREAKER_ERROR_RATE = 0.30
BREAKER_OPEN_SECONDS = 300
# Several renewals fit in one SLOT_LEASE_SECONDS, so one slow write does not lose the slot.
SLOT_RENEW_SECONDS = 20.0
QUEUE_POLL_SECONDS = 1.0
FOLLOW_POLL_SECONDS = 2.0
# Right after a deadline every squad is out of date at once. Each refresh holds a connection while
# it waits on the FPL site, so only a few run together and a slow one is not waited for.
SQUAD_REFRESHES = 2
CLOSE_SECONDS = 5.0
# About twice what one model call has cost in practice.
CUT_CALL_USD = 0.003
# How long a finished answer waits for its earlier rounds to be saved.
SAVE_WAIT_SECONDS = 3.0
QUICK_WAIT_SECONDS = 3.0
SQUAD_REFRESH_SECONDS = 8.0
BUSY_MESSAGE = "Chat is busy right now. This question was not counted, so try again in a minute."


@dataclass
class Refuse:
    status_code: int
    code: str
    message: str
    turns_left: int | None = None
    retryable: bool = False


class RoundSaver:
    """Saves the rounds of one turn in order, behind the answer.

    A round is a write per lookup, and the database can be far away. The next model call does not wait for it,
    but whatever closes the turn does. A round that could not be saved stays in unsaved and is tried again with
    the next one. What is left at the end is saved with the answer.
    """

    def __init__(self, save: Callable[[Message, list[Message]], Awaitable[None]]) -> None:
        self._save = save
        self._task: asyncio.Task[None] | None = None
        self.unsaved: list[tuple[Message, list[Message]]] = []

    def add(self, assistant: Message, tool_messages: list[Message]) -> None:
        self.unsaved.append((assistant, tool_messages))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._work_through(), name="chat-round")

    async def _work_through(self) -> None:
        while self.unsaved:
            try:
                await self._save(*self.unsaved[0])
            except Exception:
                logger.exception("chat round could not be saved yet")
                return
            self.unsaved.pop(0)

    async def finish(self) -> None:
        if self._task is None:
            return
        done, _ = await asyncio.wait([self._task], timeout=SAVE_WAIT_SECONDS)
        if not done:
            logger.warning("chat rounds were still being saved when the turn closed")


@dataclass
class Prepared:
    kind: str
    thread_id: str
    user_id: str
    turn_id: int
    user_message_id: int
    turns_left: int | None
    limits: AccountLimits
    text: str = ""
    messages: list[Message] = field(default_factory=list)
    view: Any = None
    cache: TurnCache | None = None
    replay_text: str = ""
    citations: list[Any] = field(default_factory=list)
    tools_used: list[dict[str, str]] = field(default_factory=list)
    grounding: str = "ok"
    message_id: int = 0
    data_as_of: str | None = None
    needs_title: bool = False
    charts: list[Chart] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    draws_charts: bool = False
    charged: bool = False
    # False while the question is still waiting in line for a slot.
    active: bool = True
    # Whether events() has started, and whether it has begun to record the end of the turn.
    opened: bool = False
    closing: bool = False
    saver: RoundSaver | None = None

    @property
    def shared_budget(self) -> bool:
        return self.limits.global_cost_usd is not None


@dataclass
class Breaker:
    outcomes: deque[bool] = field(default_factory=lambda: deque(maxlen=BREAKER_WINDOW))
    open_until: float = 0.0
    alerted: set[str] = field(default_factory=set)

    def allow(self) -> bool:
        return time.monotonic() >= self.open_until

    def record(self, ok: bool) -> None:
        self.outcomes.append(ok)
        if len(self.outcomes) < BREAKER_WINDOW:
            return
        errors = sum(1 for outcome in self.outcomes if not outcome)
        if errors / len(self.outcomes) > BREAKER_ERROR_RATE:
            self.open_until = time.monotonic() + BREAKER_OPEN_SECONDS
            self.outcomes.clear()
            _alert("Chat circuit breaker opened for 5 minutes")


class ChatRuntime:
    def __init__(
        self,
        *,
        settings: Settings,
        open_conn: OpenConn,
        llm: Any,
        tools: ToolRegistry,
        finaliser: Any | None = None,
        canary: str = "",
        quick_conn: OpenConn | None = None,
    ) -> None:
        self.settings = settings
        self.open_conn = open_conn
        # For work that is better skipped than kept waiting when every connection is taken.
        self.quick_conn = quick_conn or open_conn
        self.llm = llm
        self.tools = tools
        self.finaliser = finaliser or GroundingFinaliser()
        self.canary = canary or hashlib.sha256(b"fplbud-chat").hexdigest()[:16]
        self.cfg = cfg_from(settings)
        self.slots = max(settings.chat_max_concurrent_turns, 1)
        self._refreshes = asyncio.Semaphore(SQUAD_REFRESHES)
        self._refresh_tasks: set[asyncio.Task[None]] = set()
        self._closing: set[asyncio.Task[Any]] = set()
        self.live = LiveTurns()
        self._title_tasks: set[asyncio.Task[None]] = set()
        self.breaker = Breaker()

    def enabled_for(self, user_id: str) -> bool:
        if not constants.CHAT_ENABLED:
            return False
        allowed = self.settings.chat_allowed_ids
        return not allowed or user_id in allowed

    def limits_for(self, conn: Any, user_id: str, *, super_user: bool) -> AccountLimits:
        paid = not super_user and chat_repo.is_paid(conn, user_id)
        return account_limits(self.settings, super_user=super_user, paid=paid)

    async def aclose(self) -> None:
        # Nobody may be connected to these, so the server's own wait for open connections misses them.
        # No question arrives during a shutdown, so this ends when the last one would have.
        longest = self.settings.chat_queue_seconds + self.settings.chat_turn_hard_stop_seconds
        await self.live.aclose(longest if self.settings.is_production else 0)
        # Turns cut by a shutdown still have to record their cost and free their slot, and the
        # connection pool closes right after this.
        give_up = time.monotonic() + CLOSE_SECONDS
        # A cut turn starts its closing write a moment after it is cancelled, so look more than once.
        while time.monotonic() < give_up:
            await asyncio.sleep(0.1)
            if not self._closing:
                break
            await asyncio.wait(self._closing, timeout=max(0.0, give_up - time.monotonic()))
        try:
            await asyncio.wait_for(self.tools.drain(), timeout=CLOSE_SECONDS)
        except TimeoutError:
            logger.warning("chat traces were still being written at shutdown")
        close = getattr(self.llm, "aclose", None)
        if close is not None:
            await close()

    async def prepare(
        self,
        *,
        user_id: str,
        thread_id: str,
        text: str,
        client_msg_id: str | None,
        client: str | None,
        super_user: bool = False,
    ) -> Prepared | Refuse:
        if not self.breaker.allow():
            return Refuse(503, "UNAVAILABLE", "Chat is paused for a few minutes. Try again shortly.", retryable=True)
        checked = input_check(text, max_chars=self.settings.chat_max_input_chars)
        if not checked.ok:
            await asyncio.to_thread(
                self._block, user_id, thread_id, text[:500], client_msg_id, client, checked.code or "INPUT"
            )
            return Refuse(400, checked.code or "INPUT", checked.message)
        clean, suspected = sanitise_question(checked.text, limit=self.settings.chat_max_input_chars)
        if suspected:
            logger.warning("chat injection suspected user=%s", _hash(user_id, self.settings))
        if not clean:
            return Refuse(400, "EMPTY", "Ask a question about your FPL team.")
        await self._refresh_squad(user_id)
        prepared = await asyncio.to_thread(
            self._prepare_sync,
            user_id,
            thread_id,
            clean,
            client_msg_id,
            client,
            super_user,
        )
        if isinstance(prepared, Prepared):
            prepared.draws_charts = client == "web"
        if isinstance(prepared, Prepared) and prepared.needs_title:
            self.schedule_title(prepared.thread_id, prepared.user_id, prepared.text)
        return prepared

    def start(self, prepared: Prepared, client_msg_id: str | None) -> AsyncIterator[ChatEvent]:
        """Run the turn on its own, so it carries on if the reader leaves."""
        if prepared.kind == "replay":
            return self.events(prepared)
        live = LiveTurn(
            turn_id=prepared.turn_id,
            thread_id=prepared.thread_id,
            user_id=prepared.user_id,
            client_msg_id=client_msg_id,
        )
        self.live.start(live, self.events(prepared), lambda: self.close_unread(prepared))
        return live.follow()

    async def stop(
        self, user_id: str, *, thread_id: str | None = None, turn_id: int | None = None, client_msg_id: str | None = None
    ) -> bool:
        if await self.live.stop(user_id, thread_id=thread_id, turn_id=turn_id, client_msg_id=client_msg_id):
            return True
        if turn_id is None and client_msg_id is None:
            return False

        def close() -> bool:
            # It may be running on another server, which notices when it next renews its slot and then
            # records the end of the turn, with what it cost.
            with self.open_conn() as conn:
                return chat_repo.release_slot(conn, user_id, turn_id=turn_id, client_msg_id=client_msg_id)

        return await asyncio.to_thread(close)

    async def follow(self, turn_id: int, user_id: str, *, super_user: bool = False) -> AsyncIterator[ChatEvent] | None:
        """Read a turn again: live if it is running, else its saved answer. None if it is not theirs."""
        live = self.live.get(turn_id, user_id)
        if live is not None:
            return live.follow()
        saved = await asyncio.to_thread(self._saved_turn, turn_id, user_id, super_user)
        if saved is None:
            return None
        return self._follow_saved(saved, turn_id, user_id, super_user)

    async def _follow_saved(
        self, saved: dict[str, Any], turn_id: int, user_id: str, super_user: bool
    ) -> AsyncIterator[ChatEvent]:
        give_up = time.monotonic() + self.settings.chat_queue_seconds + self.settings.chat_turn_hard_stop_seconds
        # Running on another server. Its steps cannot be seen from here, only that it ends.
        while saved["status"] == "running" and time.monotonic() < give_up:
            yield StatusEvent(phase="thinking")
            await asyncio.sleep(FOLLOW_POLL_SECONDS)
            again = await asyncio.to_thread(self._saved_turn, turn_id, user_id, super_user)
            if again is None:
                break
            saved = again
        if saved["answer"] is None:
            yield ErrorEvent(code="UNANSWERED", message=unanswered(saved), retryable=True)
            yield DoneEvent(turn_id=turn_id, status="error")
            return
        async for event in _replay(saved["answer"]):
            yield event

    def _saved_turn(self, turn_id: int, user_id: str, super_user: bool) -> dict[str, Any] | None:
        with self.open_conn() as conn:
            turn = chat_repo.turn_with_answer(conn, turn_id, user_id)
            if turn is None:
                return None
            answer = turn["answer"]
            if answer is not None:
                limits = self.limits_for(conn, user_id, super_user=super_user)
                answer = Prepared(
                    kind="replay",
                    thread_id=str(turn["thread_id"]),
                    user_id=user_id,
                    turn_id=turn_id,
                    user_message_id=0,
                    turns_left=chat_repo.turns_remaining(conn, user_id, limits.turns_per_day),
                    limits=limits,
                    replay_text=str(answer["content"]),
                    citations=answer["citations"] or [],
                    grounding=str(turn["grounding"]),
                    message_id=int(answer["id"]),
                    charts=_saved_charts(conn, str(turn["thread_id"]), turn_id),
                )
            return {"status": turn["status"], "error_code": turn["error_code"], "answer": answer}

    async def _refresh_squad(self, user_id: str) -> None:
        def refresh() -> None:
            # Its own event loop in a worker thread: the reads and writes in it are blocking.
            with self.open_conn() as conn:
                asyncio.run(refresh_published_squad(conn, self.settings, user_id))

        async def limited() -> None:
            async with self._refreshes:
                await asyncio.to_thread(refresh)

        # Shielded, so a refresh nobody waits for any more keeps its place until its thread lets go
        # of the connection. It still saves the squad for the next question.
        task = asyncio.create_task(limited(), name="chat-squad")
        self._refresh_tasks.add(task)
        task.add_done_callback(self._refresh_tasks.discard)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=SQUAD_REFRESH_SECONDS)
        except TimeoutError:
            logger.warning("published squad refresh is slow; answering with the saved squad")
        except Exception:
            logger.exception("published squad refresh failed")

    def _block(
        self,
        user_id: str,
        thread_id: str,
        text: str,
        client_msg_id: str | None,
        client: str | None,
        code: str,
    ) -> None:
        with self.open_conn() as conn:
            chat_repo.record_blocked(
                conn,
                user_id=user_id,
                thread_id=thread_id,
                text=text,
                client_msg_id=client_msg_id,
                client=client,
                prompt_version=PROMPT_VERSION,
                error_code=code,
            )

    def _prepare_sync(
        self,
        user_id: str,
        thread_id: str,
        text: str,
        client_msg_id: str | None,
        client: str | None,
        super_user: bool,
    ) -> Prepared | Refuse:
        with self.open_conn() as conn:
            limits = self.limits_for(conn, user_id, super_user=super_user)
            try:
                chat_repo.sweep_dead_turns(conn)
                conn.commit()
            except Exception:
                # Housekeeping for other people's turns must not cost this user their question.
                logger.exception("chat sweep failed")
                conn.rollback()
            claim = chat_repo.claim_turn(
                conn,
                user_id=user_id,
                thread_id=thread_id,
                text=text,
                client_msg_id=client_msg_id,
                client=(client or "")[:40] or None,
                prompt_version=PROMPT_VERSION,
                rules_version=RULES_VERSION,
                data_version=None,
                daily_cap=limits.turns_per_day,
                global_cap_usd=limits.global_cost_usd,
                daily_cost_usd=limits.daily_cost_usd,
                running_cap=limits.running_turns,
                minute_cap=limits.turns_per_minute,
                slots=self.slots,
                queue_length=max(self.settings.chat_queue_length, 0),
            )
            # Locks from the claim are shared with other users. Let go before the slower reads below.
            conn.commit()
            status = str(claim["status"])
            if status == "missing":
                return Refuse(404, "NOT_FOUND", "Thread not found.")
            if status == "busy":
                return Refuse(409, "TURN_IN_PROGRESS", "A question is already running in this thread.")
            if status == "user_busy":
                return Refuse(
                    409, "USER_BUSY", "You already have an answer running in another chat. Wait for it, or open that chat and stop it."
                )
            if status == "too_fast":
                return Refuse(429, "TOO_FAST", "You're asking too quickly. Wait a minute and try again.")
            if status == "full":
                return Refuse(503, "BUSY", BUSY_MESSAGE, retryable=True)
            if status == "capped":
                if claim.get("scope") == "global":
                    return Refuse(503, "GLOBAL_CAP", "Chat is paused until tomorrow.", turns_left=0)
                if claim.get("scope") == "cost":
                    return Refuse(
                        429,
                        "CAPPED",
                        f"You've reached today's chat limit on the {limits.plan} plan. It resets at 00:00 UTC.",
                        turns_left=0,
                    )
                return Refuse(
                    429,
                    "CAPPED",
                    f"You've used all {limits.turns_per_day} of today's questions on the {limits.plan} plan. "
                    "They reset at 00:00 UTC.",
                    turns_left=0,
                )
            if status == "replay":
                trace = chat_repo.load_turn_trace(conn, int(claim["turn_id"]))
                used = _tools_from_trace(trace)
                return Prepared(
                    kind="replay",
                    thread_id=thread_id,
                    user_id=user_id,
                    turn_id=int(claim["turn_id"]),
                    user_message_id=int(claim.get("user_message_id") or 0),
                    turns_left=claim.get("turns_left"),
                    limits=limits,
                    replay_text=str(claim.get("text") or ""),
                    citations=list(claim.get("citations") or []),
                    grounding=str(claim.get("grounding") or "ok"),
                    message_id=int(claim.get("message_id") or 0),
                    charts=_saved_charts(conn, thread_id, int(claim["turn_id"])),
                    tools_used=used,
                )
        try:
            with self.open_conn() as conn:
                return self._read_context(conn, claim, limits, user_id=user_id, thread_id=thread_id, text=text)
        except Exception:
            # On a fresh connection: a lost one may be what went wrong.
            with self.open_conn() as conn:
                chat_repo.refund_turn(
                    conn,
                    int(claim["turn_id"]),
                    user_id=user_id,
                    charged=bool(claim.get("charged")),
                    error_code="CONTEXT",
                )
            raise

    def _read_context(
        self,
        conn: Any,
        claim: dict[str, Any],
        limits: AccountLimits,
        *,
        user_id: str,
        thread_id: str,
        text: str,
    ) -> Prepared:
        thread = chat_repo.get_thread(conn, thread_id, user_id) or {}
        cache = TurnCache()
        token = activate_cache(cache)
        try:
            now = datetime.now(UTC)
            view = build_context(conn, user_id, now=now)
            history, links = number_history(chat_repo.model_messages(conn, thread_id))
            # The model reads links by number. The address stays in the saved message, for the user.
            asked = number_links(text, links)
            stored = thread.get("context") if isinstance(thread.get("context"), dict) else None
            messages, _pinned, to_pin, update = prompt_messages(
                canary=self.canary,
                view=view,
                stored_context=stored,
                history_rows=history,
                history_budget=self.settings.chat_history_token_budget,
            )
            if to_pin is not None:
                write_context = chat_repo.replace_context if stored else chat_repo.pin_context
                write_context(conn, thread_id, to_pin, view.data_version)
            if update:
                chat_repo.append_messages(
                    conn,
                    thread_id,
                    int(claim["turn_id"]),
                    [{"role": "system", "content": update}],
                )
            _stamp_version(conn, int(claim["turn_id"]), view.data_version)
            if not messages or messages[-1].role != "user" or messages[-1].content != asked:
                messages.append(Message(role="user", content=asked))
            add_clock(messages, now)
            apply_mentions(conn, asked, view, messages)
        finally:
            reset_cache(token)
        return Prepared(
            kind="start",
            thread_id=thread_id,
            user_id=user_id,
            turn_id=int(claim["turn_id"]),
            user_message_id=int(claim["user_message_id"]),
            turns_left=claim.get("turns_left"),
            limits=limits,
            text=text,
            messages=messages,
            view=view,
            cache=cache,
            links=links,
            data_as_of=view.data_as_of,
            needs_title=bool(claim.get("needs_title")),
            charged=bool(claim.get("charged")),
            active=bool(claim.get("active", True)),
        )

    def schedule_title(self, thread_id: str, user_id: str, text: str) -> None:
        task = asyncio.create_task(
            write_thread_title(self.open_conn, self.settings, thread_id, user_id, text),
            name="chat-title",
        )
        self._title_tasks.add(task)
        task.add_done_callback(self._title_tasks.discard)
        task.add_done_callback(_log_title_task)

    async def events(self, prepared: Prepared) -> AsyncIterator[ChatEvent]:
        if prepared.kind == "replay":
            async for event in _replay(prepared):
                yield event
            return
        prepared.opened = True
        # Ties the saved turn to this request's trace: search the logs for turn=<id>.
        logger.info("chat turn started turn=%s thread=%s", prepared.turn_id, prepared.thread_id)
        started = time.perf_counter()
        first_token: int | None = None
        meter = Usage()
        tool_spend = Usage()
        finished = False
        outcome: LoopFinished | None = None
        failed: LoopFailed | None = None
        renewing: asyncio.Task[None] | None = None
        try:
            yield TurnStart(
                turn_id=prepared.turn_id,
                thread_id=prepared.thread_id,
                user_message_id=prepared.user_message_id,
                prompt_version=PROMPT_VERSION,
                model=self.cfg.model,
            )
            if not prepared.active:
                async for place in self._wait_in_line(prepared):
                    yield StatusEvent(phase="queued", position=place)
                if not prepared.active:
                    prepared.closing = True
                    await self._settle(self._refund, prepared)
                    finished = True
                    yield ErrorEvent(
                        code="BUSY",
                        message=BUSY_MESSAGE,
                        retryable=True,
                        turns_left_today=_refunded(prepared),
                    )
                    yield DoneEvent(turn_id=prepared.turn_id, status="error")
                    return
                started = time.perf_counter()
            renewing = asyncio.create_task(self._keep_slot(prepared), name="chat-slot")
            ctx = _tool_context(prepared, self.settings, self.quick_conn)
            ctx.spend = tool_spend
            proposals: list[MemoryProposalEvent] = []

            async def save(assistant: Message, tool_messages: list[Message]) -> None:
                await self._persist_round(prepared, assistant, tool_messages)

            saver = prepared.saver = RoundSaver(save)

            async def on_round(assistant: Message, tool_messages: list[Message]) -> None:
                proposals.extend(_memory_proposals(assistant, tool_messages))
                prepared.charts.extend(_new_charts(assistant, tool_messages, prepared.charts))
                saver.add(assistant, tool_messages)

            async for item in run_turn(
                prepared.messages,
                llm=_Meter(self.llm, meter, hold=self.settings.chat_price_input_per_mtok is None),
                tools=self.tools,
                cfg=self.cfg,
                ctx=ctx,
                context=prepared.view,
                finaliser=self.finaliser,
                on_round=on_round,
                turn_id=prepared.turn_id,
                canary=self.canary,
                prompt_text=prepared.messages[0].content if prepared.messages else "",
            ):
                if isinstance(item, LoopFinished):
                    outcome = item
                    break
                if isinstance(item, LoopFailed):
                    failed = item
                    break
                if first_token is None and getattr(item, "text", None):
                    first_token = int((time.perf_counter() - started) * 1000)
                yield item
            if failed is not None:
                self.breaker.record(False)
                prepared.closing = True
                await self._settle(self._fail, prepared, failed, meter, tool_spend)
                yield ErrorEvent(
                    code=failed.code,
                    message=failed.message,
                    retryable=failed.retryable,
                    turns_left_today=prepared.turns_left,
                )
                yield DoneEvent(turn_id=prepared.turn_id, status="error")
                return
            if outcome is None:
                failed = LoopFailed("UNAVAILABLE", "Chat is unavailable right now.", True, meter)
                self.breaker.record(False)
                prepared.closing = True
                await self._settle(self._fail, prepared, failed, meter, tool_spend)
                yield ErrorEvent(code="UNAVAILABLE", message=failed.message, retryable=True, turns_left_today=prepared.turns_left)
                yield DoneEvent(turn_id=prepared.turn_id, status="error")
                return
            self.breaker.record(True)
            prepared.closing = True
            message_id = await self._settle(
                self._complete, prepared, outcome, meter, tool_spend, started, first_token
            )
            finished = True
            await asyncio.to_thread(_note_spend, self, prepared.user_id)
            yield MessageFinal(
                message_id=message_id,
                text=outcome.text,
                citations=_citations(outcome.citations),
                data_as_of=outcome.data_as_of,
                tools_used=[ToolUse(name=item["name"], args_brief=item["args_brief"]) for item in outcome.tools_used],
                grounding=outcome.grounding,
                disclaimers=list(outcome.disclaimers),
                charts=prepared.charts,
            )
            for proposal in proposals:
                yield proposal
            yield UsageEvent(turns_left_today=prepared.turns_left, tokens=_tokens(outcome.usage))
            yield DoneEvent(turn_id=prepared.turn_id, status="fallback" if outcome.grounding == "fallback" else "ok")
        except (asyncio.CancelledError, GeneratorExit):
            # Once a closing write has begun, it runs to its end by itself.
            if not prepared.closing:
                if prepared.active:
                    await self._settle(self._abandon, prepared, meter, tool_spend)
                else:
                    await self._settle(self._refund, prepared, "STOPPED")
            raise
        except Exception:
            # Without this the turn stays "running" and locks the user out until its slot lapses.
            logger.exception("chat turn crashed turn=%s", prepared.turn_id)
            if finished:
                return
            prepared.closing = True
            crashed = LoopFailed("UNAVAILABLE", "Chat is unavailable right now.", True, meter)
            await self._settle(self._fail, prepared, crashed, meter, tool_spend)
            yield ErrorEvent(
                code=crashed.code, message=crashed.message, retryable=True, turns_left_today=prepared.turns_left
            )
            yield DoneEvent(turn_id=prepared.turn_id, status="error")
        finally:
            if renewing is not None:
                renewing.cancel()
            unfinished = failed.code if failed is not None else "incomplete"
            logger.info(
                "chat turn user=%s turn=%s status=%s in=%s out=%s",
                _hash(prepared.user_id, self.settings),
                prepared.turn_id,
                "ok" if finished else unfinished,
                meter.input_tokens,
                meter.output_tokens,
            )

    async def _wait_in_line(self, prepared: Prepared) -> AsyncIterator[int]:
        """Yield the place in line each time it changes. Sets prepared.active once a slot is ours."""

        def look() -> int | None:
            with self.open_conn() as conn:
                return chat_repo.take_slot(conn, prepared.turn_id, slots=self.slots)

        give_up = time.monotonic() + self.settings.chat_queue_seconds
        shown: int | None = None
        while True:
            try:
                place = await asyncio.to_thread(look)
            except Exception:
                # A full pool or a slow database is what a busy spell looks like. Keep the place.
                logger.warning("chat queue check failed turn=%s", prepared.turn_id, exc_info=True)
                place = shown or 1
            if place == 0:
                prepared.active = True
                return
            if place is None or time.monotonic() >= give_up:
                return
            if place != shown:
                shown = place
                yield place
            # Those further back look less often. The jitter keeps a crowd from looking all at once.
            pause = QUEUE_POLL_SECONDS * (1 if place <= 3 else 2) * random.uniform(0.8, 1.2)
            await asyncio.sleep(max(0.0, min(pause, give_up - time.monotonic())))

    async def _settle(self, work: Callable[..., Any], prepared: Prepared, *args: Any) -> Any:
        """Run a write that closes a turn, to its end, whatever happens to the caller.

        When a reader disconnects, the server cancels this task again and again until it ends. An
        ordinary await would be cancelled before the write began, and the user would stay locked out.
        """

        async def close() -> Any:
            if prepared.saver is not None:
                await prepared.saver.finish()
            return await asyncio.to_thread(work, prepared, *args)

        task = asyncio.create_task(close(), name="chat-close")
        self._closing.add(task)
        task.add_done_callback(self._closed)
        return await asyncio.shield(task)

    def _closed(self, task: asyncio.Task[Any]) -> None:
        self._closing.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("chat turn could not be closed", exc_info=task.exception())

    def close_unread(self, prepared: Prepared) -> None:
        """For a reader who left before the first event, when events() never ran."""
        if prepared.kind != "start" or prepared.opened:
            return
        prepared.opened = True
        task = asyncio.create_task(asyncio.to_thread(self._refund, prepared, "STOPPED"), name="chat-close")
        self._closing.add(task)
        task.add_done_callback(self._closed)

    async def _keep_slot(self, prepared: Prepared) -> None:
        def renew() -> bool:
            with self.open_conn() as conn:
                return chat_repo.renew_slot(conn, prepared.turn_id)

        while True:
            await asyncio.sleep(SLOT_RENEW_SECONDS)
            try:
                kept = await asyncio.to_thread(renew)
            except Exception:
                logger.exception("chat slot renewal failed turn=%s", prepared.turn_id)
                continue
            if not kept and not prepared.closing:
                self.live.lost(prepared.turn_id)

    def _refund(self, prepared: Prepared, error_code: str = "BUSY") -> None:
        with self.open_conn() as conn:
            chat_repo.refund_turn(
                conn,
                prepared.turn_id,
                user_id=prepared.user_id,
                charged=prepared.charged,
                error_code=error_code,
            )

    async def _persist_round(self, prepared: Prepared, assistant: Message, tool_messages: list[Message]) -> None:
        def write() -> None:
            with self.open_conn() as conn:
                chat_repo.save_round(
                    conn, prepared.thread_id, prepared.turn_id, rows_for_round(assistant, tool_messages)
                )

        await asyncio.to_thread(write)

    def _complete(
        self,
        prepared: Prepared,
        outcome: LoopFinished,
        meter: Usage,
        tool_spend: Usage,
        started: float,
        first_token: int | None,
    ) -> int:
        usage, cost = _turn_spend(meter, tool_spend, self.settings)
        status = "fallback" if outcome.grounding == "fallback" else "ok"
        late = list(prepared.saver.unsaved) if prepared.saver is not None else []
        with self.open_conn() as conn:
            for assistant, tool_messages in late:
                chat_repo.save_round(
                    conn, prepared.thread_id, prepared.turn_id, rows_for_round(assistant, tool_messages)
                )
            return chat_repo.complete_turn(
                conn,
                turn_id=prepared.turn_id,
                thread_id=prepared.thread_id,
                user_id=prepared.user_id,
                text=outcome.text,
                citations=[item.model_dump(mode="json") for item in _citations(outcome.citations)],
                status=status,
                model=self.cfg.model,
                rounds=outcome.rounds,
                tool_call_count=outcome.tool_call_count,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_tokens=usage.cached_tokens,
                cost_usd=cost,
                latency_ms=int((time.perf_counter() - started) * 1000),
                first_token_ms=first_token,
                grounding_flags={"flags": outcome.flags} if outcome.flags else None,
                repaired=outcome.repaired,
                error_code=outcome.error_code,
                shared_budget=prepared.shared_budget,
            )

    def _fail(self, prepared: Prepared, failed: LoopFailed, meter: Usage, tool_spend: Usage) -> None:
        usage, cost = _turn_spend(meter, tool_spend, self.settings)
        with self.open_conn() as conn:
            chat_repo.fail_turn(
                conn,
                prepared.turn_id,
                user_id=prepared.user_id,
                error_code=failed.code,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=cost,
                shared_budget=prepared.shared_budget,
            )

    def _abandon(self, prepared: Prepared, meter: Usage, tool_spend: Usage) -> None:
        usage, cost = _turn_spend(meter, tool_spend, self.settings)
        with self.open_conn() as conn:
            chat_repo.abandon_turn(
                conn,
                prepared.turn_id,
                user_id=prepared.user_id,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_tokens=usage.cached_tokens,
                cost_usd=cost,
                shared_budget=prepared.shared_budget,
            )


class _Meter:
    def __init__(self, inner: Any, usage: Usage, *, hold: bool) -> None:
        self.inner = inner
        self.usage = usage
        self.hold = hold

    async def stream(self, messages: list[Message], **kwargs: Any) -> Any:
        try:
            turn = await self.inner.stream(messages, **kwargs)
        except asyncio.CancelledError:
            # The provider still charges for a call we cut, but never tells us how much.
            if self.hold:
                self.usage.add(Usage(cost_usd=CUT_CALL_USD))
            raise
        self.usage.add(turn.usage)
        return turn


def cfg_from(settings: Settings) -> ChatCfg:
    return ChatCfg(
        max_rounds=settings.chat_max_tool_rounds,
        max_tool_calls=settings.chat_max_tool_calls,
        turn_timeout_s=settings.chat_turn_timeout_seconds,
        hard_stop_s=settings.chat_turn_hard_stop_seconds,
        max_output_tokens=settings.chat_max_output_tokens,
        turn_input_token_cap=settings.chat_turn_input_token_cap,
        max_input_chars=settings.chat_max_input_chars,
        history_token_budget=settings.chat_history_token_budget,
        tool_result_token_cap=settings.chat_tool_result_token_cap,
        tool_result_hard_cap=max(settings.chat_tool_result_token_cap * 2, 3000),
        model=settings.resolved_chat_model,
        fallback_model=settings.chat_llm_fallback_model,
        reasoning_effort=settings.chat_reasoning_effort,
    )


def build_chat_runtime(settings: Settings, pool: ConnectionPool) -> ChatRuntime:
    opener = committed(pool)
    slots = max(1, settings.db_pool_max_size - 2)
    llm = OpenAICompatClient(
        api_key=settings.resolved_chat_api_key,
        base_url=settings.resolved_chat_base_url,
        model=settings.resolved_chat_model,
        fallback_model=settings.chat_llm_fallback_model,
        timeout=settings.chat_model_silence_seconds,
        site_url=settings.next_public_site_url,
        reasoning_effort=settings.chat_reasoning_effort,
        service_tier=settings.chat_service_tier,
    )
    return ChatRuntime(
        settings=settings,
        open_conn=opener,
        quick_conn=committed(pool, wait_s=QUICK_WAIT_SECONDS),
        llm=llm,
        tools=build_registry(opener, settings, db_slots=slots),
        finaliser=GroundingFinaliser(),
    )


def committed(pool: ConnectionPool, *, wait_s: float | None = None) -> OpenConn:
    @contextmanager
    def open_conn() -> Any:
        with pooled_connection(pool, wait_s=wait_s) as conn:
            try:
                yield conn
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()

    return open_conn


def _log_title_task(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("chat title failed error=%s", type(exc).__name__)


def _stamp_version(conn: Any, turn_id: int, data_version: int | None) -> None:
    conn.execute(
        "update chat_turns set data_version = %s where id = %s",
        [data_version, turn_id],
    )


def _refunded(prepared: Prepared) -> int | None:
    if prepared.turns_left is None or not prepared.charged:
        return prepared.turns_left
    return prepared.turns_left + 1


def _tool_context(prepared: Prepared, settings: Settings, open_conn: OpenConn) -> ToolContext:
    view = prepared.view
    weights = getattr(view, "weights", None)
    cache = prepared.cache or TurnCache(data_version=getattr(view, "data_version", None))
    return ToolContext(
        user_id=prepared.user_id,
        entry_id=None,
        season_id=view.season_id or None,
        weights=dict(weights) if isinstance(weights, dict) else {},
        snapshot_id=view.snapshot_id,
        data_version=view.data_version,
        now=datetime.now(UTC),
        has_team=bool(view.has_team),
        max_hits=int(view.max_hits),
        default_horizon=int(view.default_horizon),
        onboarded=bool(view.has_team),
        thread_id=prepared.thread_id,
        open_conn=open_conn,
        hours_to_deadline=view.hours_to_deadline,
        cache=cache,
        links=prepared.links,
        draws_charts=prepared.draws_charts,
    )


def _new_charts(assistant: Message, tool_messages: list[Message], shown: list[Chart]) -> list[Chart]:
    asked = {call.id for call in assistant.tool_calls if call.name == "show_chart"}
    found = charts_from(message.content for message in tool_messages if message.tool_call_id in asked)
    return [chart for chart in found if chart not in shown]


def _saved_charts(conn: Any, thread_id: str, turn_id: int) -> list[Chart]:
    return charts_from(str(row["content"]) for row in chat_repo.chart_results(conn, thread_id, turn_id=turn_id))


def _memory_proposals(assistant: Message, tool_messages: list[Message]) -> list[MemoryProposalEvent]:
    names = {call.id: call.name for call in assistant.tool_calls}
    found: list[MemoryProposalEvent] = []
    for message in tool_messages:
        if names.get(message.tool_call_id or "") != "save_preference":
            continue
        try:
            payload = json.loads(message.content)
        except json.JSONDecodeError:
            continue
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or "proposal_id" not in data:
            continue
        found.append(
            MemoryProposalEvent(
                proposal_id=int(data["proposal_id"]),
                key=str(data.get("key") or ""),
                value=str(data.get("value") or ""),
                label=str(data.get("label") or data.get("key") or "Preference"),
            )
        )
    return found


def _citations(items: list[Any]) -> list[Citation]:
    parsed: list[Citation] = []
    for item in items:
        if isinstance(item, Citation):
            parsed.append(item)
        elif isinstance(item, dict) and "player_id" in item:
            parsed.append(Citation.model_validate(item))
    return parsed


def _tokens(usage: Usage) -> dict[str, int]:
    return {
        "input": usage.input_tokens,
        "output": usage.output_tokens,
        "cached": usage.cached_tokens,
    }


def _turn_spend(meter: Usage, tool_spend: Usage, settings: Settings) -> tuple[Usage, float | None]:
    """Everything the turn bought: each model call, the repair pass, and calls tools made."""
    total = Usage()
    total.add(meter)
    total.add(tool_spend)
    costs = [cost for cost in (_cost(meter, settings), _cost(tool_spend, settings)) if cost is not None]
    return total, sum(costs) if costs else None


def _cost(usage: Usage, settings: Settings) -> float | None:
    if usage.cost_usd is not None:
        return usage.cost_usd
    price_in = settings.chat_price_input_per_mtok
    price_out = settings.chat_price_output_per_mtok
    if price_in is None or price_out is None:
        return None
    cached = usage.cached_tokens
    fresh = max(0, usage.input_tokens - cached)
    cached_price = settings.chat_price_cached_per_mtok or 0
    return (fresh * price_in + cached * cached_price + usage.output_tokens * price_out) / 1_000_000


def _tools_from_trace(trace: dict[str, Any] | None) -> list[dict[str, str]]:
    if not trace:
        return []
    used: list[dict[str, str]] = []
    for row in trace.get("tool_calls") or []:
        brief = str(row.get("args") or "")
        used.append({"name": str(row.get("name") or ""), "args_brief": brief[:120]})
    return used


def _hash(user_id: str, settings: Settings) -> str:
    salt = settings.internal_api_secret or "fplbud"
    return hashlib.sha256(f"{salt}:{user_id}".encode()).hexdigest()[:16]


def _alert(message: str) -> None:
    # Sentry drops this without a word when it has no DSN, so it is logged as well.
    logger.error("chat alert: %s", message)
    try:
        import sentry_sdk

        sentry_sdk.capture_message(message)
    except Exception:
        logger.exception("chat alert could not be sent to Sentry")


def _note_spend(runtime: ChatRuntime, user_id: str) -> None:
    try:
        with runtime.open_conn() as conn:
            spent = chat_repo.global_spend(conn)
    except Exception:
        logger.exception("chat spend check failed")
        return
    cap = runtime.settings.chat_global_daily_cost_usd
    if cap <= 0:
        return
    ratio = spent / cap
    day = datetime.now(UTC).date().isoformat()
    for mark, label in ((1.0, "100"), (0.8, "80"), (0.5, "50")):
        if ratio + 1e-9 < mark:
            continue
        key = f"{day}:{label}"
        if key in runtime.breaker.alerted:
            break
        runtime.breaker.alerted.add(key)
        _alert(f"Chat daily spend reached {label}% of the cap")
        break


def unanswered(turn: dict[str, Any]) -> str:
    """Why a finished turn has no answer, for someone who was not there to see it."""
    if turn["error_code"] == "BUSY":
        return "Chat was too busy to answer this. It was not counted, so try again."
    if turn["status"] == "abandoned" or turn["error_code"] == "STOPPED":
        return "This answer was stopped before it finished."
    return "This question was not answered."


async def _replay(prepared: Prepared) -> AsyncIterator[ChatEvent]:
    yield TurnStart(
        turn_id=prepared.turn_id,
        thread_id=prepared.thread_id,
        user_message_id=prepared.user_message_id,
        prompt_version=PROMPT_VERSION,
        model="",
    )
    grounding = prepared.grounding if prepared.grounding in {"ok", "repaired", "fallback"} else "ok"
    yield MessageFinal(
        message_id=prepared.message_id,
        text=prepared.replay_text,
        citations=_citations(prepared.citations),
        tools_used=[ToolUse(name=item["name"], args_brief=item["args_brief"]) for item in prepared.tools_used],
        grounding=grounding,  # type: ignore[arg-type]
        charts=prepared.charts,
    )
    yield UsageEvent(turns_left_today=prepared.turns_left, tokens={"input": 0, "output": 0, "cached": 0})
    yield DoneEvent(turn_id=prepared.turn_id, status="ok" if grounding != "fallback" else "fallback")
    await asyncio.sleep(0)
