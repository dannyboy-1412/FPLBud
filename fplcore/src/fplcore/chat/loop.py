from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Protocol

from fplcore.chat.events import ChatEvent, MessageDelta, StatusEvent, ToolEnd, ToolStart
from fplcore.chat.evidence import (
    BRIEF_MARK,
    REVIEW_MARK,
    Decision,
    brief_message,
    decision_kind,
    gap_message,
    missing_lenses,
    review_message,
)
from fplcore.chat.guard import (
    Finalised,
    IdentityFinaliser,
    collect_numbers,
    drop_data_stamp,
    fallback_from_results,
    figures_in_text,
    parse_markup,
    speak_as_advice,
)
from fplcore.chat.prompt import FORCE_FINAL_INSTRUCTION, ContextView
from fplcore.chat.registry import ToolRegistry
from fplcore.chat.types import (
    ChatCfg,
    Corpus,
    GroundingState,
    Message,
    ModelTurn,
    ToolCall,
    ToolContext,
    ToolResult,
    TurnCounters,
    Usage,
)

logger = logging.getLogger("fplbud.chat")

INVALID_CODES = {"INVALID_ARGUMENT", "UNKNOWN_TOOL"}
# Kept back from the hard stop so the grounding check still runs after the model or a tool is cut.
CHECK_RESERVE_S = 15.0


class AnswerFinaliser(Protocol):
    async def finalise(self, draft: str, *, llm: Any, cfg: ChatCfg, corpus: Corpus) -> Finalised: ...


class LlmLike(Protocol):
    async def stream(
        self,
        messages: list[Message],
        *,
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        temperature: float = 0.2,
        on_text: Callable[[str], None] | None = None,
    ) -> ModelTurn: ...


OnRound = Callable[[Message, list[Message]], Awaitable[None]]


@dataclass
class LoopFinished:
    text: str
    grounding: GroundingState
    citations: list[Any]
    tools_used: list[dict[str, str]]
    data_as_of: str | None
    flags: list[dict[str, str]]
    usage: Usage
    rounds: int
    tool_call_count: int
    repaired: bool
    disclaimers: list[str] = field(default_factory=list)
    error_code: str | None = None
    finish_reason: str | None = None


@dataclass
class LoopFailed:
    code: str
    message: str
    retryable: bool
    usage: Usage
    rounds: int = 0
    tool_call_count: int = 0


def tool_label(name: str, arguments: dict[str, Any] | None) -> str:
    labels = {
        "get_gameweek_context": "Checking the deadline",
        "get_my_team": "Reading your squad",
        "search_players": "Searching players",
        "get_player": "Looking up a player",
        "compare_players": "Comparing players",
        "get_fixtures": "Checking fixtures",
        "get_market_movers": "Checking prices",
        "get_insights": "Checking the shortlist",
        "explain_topic": "Checking the rules",
        "evaluate_transfers": "Checking that transfer",
        "save_preference": "Noting a preference",
        "resolve_players": "Resolving names",
        "get_captain_options": "Checking captain options",
        "get_best_lineup": "Checking the lineup",
        "review_my_squad": "Reviewing your squad",
        "get_team_results": "Checking results",
        "get_player_record": "Reading the player's record",
        "analyse_player": "Analysing the player",
        "get_head_to_head": "Checking the head-to-head",
        "analyse_matchup": "Previewing the fixture",
        "get_team_stats": "Checking club stats",
        "rank_players": "Ranking players",
        "load_skill": "Reading the playbook",
        "calculate": "Running the numbers",
        "search_news": "Searching the latest news",
        "get_live_gameweek": "Checking live scores",
        "get_my_season": "Checking your season",
        "get_my_past_squad": "Reading your earlier squad",
        "read_link": "Reading your link",
        "search_past_chats": "Looking through your earlier chats",
        "show_chart": "Drawing a chart",
        "scout_my_squad": "Scouting your squad",
        "scout_targets": "Scouting targets",
        "draft_full_squad": "Building your squad",
    }
    label = labels.get(name, "Looking that up")
    if name == "get_player" and arguments:
        named = arguments.get("name")
        if isinstance(named, str) and named:
            return f"Looking up {named[:40]}"
    return label


def _summary(result: ToolResult) -> str | None:
    if not result.ok or not result.data:
        return None
    counts = (("starters", "players"), ("players", "players"), ("results", "players"), ("matches", "matches"))
    for key, noun in counts:
        value = result.data.get(key)
        if isinstance(value, list):
            return f"{len(value)} {noun}"
    return None


def _tools_used(calls: list[tuple[ToolCall, ToolResult]]) -> list[dict[str, str]]:
    used = []
    for call, _result in calls:
        brief = call.canonical_args()
        if len(brief) > 120:
            brief = brief[:117] + "..."
        used.append({"name": call.name, "args_brief": brief, "arguments": call.canonical_args()})
    return used


def _as_of(results: list[ToolResult], context: ContextView) -> str | None:
    stamps = [result.as_of for result in results if result.as_of]
    if stamps:
        return max(stamps)
    return context.data_as_of


class _HardStop:
    """When each part of the turn is cut, counted from the moment the turn starts."""

    def __init__(self, hard_stop_s: float) -> None:
        self.started = monotonic()
        end = self.started + hard_stop_s
        reserve = min(CHECK_RESERVE_S, hard_stop_s / 4)
        # How long cut work gets to clean up. After that it is left behind rather than waited for.
        self.grace = reserve / 10
        self.answer_by = end - reserve
        self.check_by = end - self.grace


async def _stop(tasks: Sequence[asyncio.Future[Any]], grace: float) -> None:
    """Cancel what is still running. asyncio.wait never swallows a cancel aimed at the turn itself."""
    running = [task for task in tasks if not task.done()]
    if not running:
        return
    for task in running:
        task.cancel()
    done, _ = await asyncio.wait(running, timeout=grace)
    for task in done:
        if not task.cancelled():
            task.exception()  # Read it, or asyncio logs it as never retrieved.


async def _finish_by[T](works: Sequence[Awaitable[T]], by: float, grace: float) -> list[asyncio.Future[T] | None]:
    """Run works together until the deadline. Each comes back finished, or as None if it was cut.

    Work that needs no waiting finishes even when the deadline has already passed.
    """
    tasks = [asyncio.ensure_future(work) for work in works]
    try:
        await asyncio.wait(tasks, timeout=max(by - monotonic(), 0))
        return [task if task.done() else None for task in tasks]
    finally:
        await _stop(tasks, grace)


class _Round:
    """Yields text deltas as they arrive, then exposes the finished ModelTurn.

    `cut` is set instead when the hard stop arrives before the model has finished.
    """

    def __init__(
        self,
        llm: LlmLike,
        messages: list[Message],
        *,
        tools: list[dict[str, Any]] | None,
        cfg: ChatCfg,
        round_no: int,
        attempt: int,
        stop: _HardStop,
    ) -> None:
        self.llm = llm
        self.messages = messages
        self.tools = tools
        self.cfg = cfg
        self.round_no = round_no
        self.attempt = attempt
        self.turn: ModelTurn | None = None
        self.error: BaseException | None = None
        self.stop = stop
        self.cut = False

    async def __aiter__(self) -> AsyncIterator[MessageDelta]:
        if monotonic() >= self.stop.answer_by:
            self.cut = True
            return
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        async def drive() -> None:
            try:
                turn = await self.llm.stream(
                    self.messages,
                    tools=self.tools,
                    max_tokens=self.cfg.max_output_tokens,
                    temperature=self.cfg.temperature,
                    on_text=lambda text: queue.put_nowait(("text", text)),
                )
                queue.put_nowait(("done", turn))
            except BaseException as exc:
                queue.put_nowait(("err", exc))

        task = asyncio.create_task(drive())
        try:
            while True:
                # A reply that finished while the reader was slow still counts, however late it is read.
                left = None if task.done() else self.stop.answer_by - monotonic()
                if left is not None and left <= 0:
                    self.cut = True
                    return
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=left)
                except TimeoutError:
                    continue
                if kind == "text":
                    yield MessageDelta(text=str(payload), round=self.round_no, attempt=self.attempt)
                elif kind == "done":
                    self.turn = payload
                    return
                else:
                    self.error = payload
                    return
        finally:
            await _stop([task], self.stop.grace)


async def run_turn(
    messages: list[Message],
    *,
    llm: LlmLike,
    tools: ToolRegistry,
    cfg: ChatCfg,
    ctx: ToolContext,
    context: ContextView,
    finaliser: AnswerFinaliser | None = None,
    on_round: OnRound | None = None,
    turn_id: int | None = None,
    canary: str = "",
    prompt_text: str = "",
) -> AsyncIterator[ChatEvent | LoopFinished | LoopFailed]:
    """One user turn, the way frontier assistants run it.

    The model sees every tool on every round and decides what to read, in parallel where it can.
    The loop ends when the model answers without calling a tool. Budgets only exist to stop a
    runaway turn: when one is hit the tools are taken away and the model answers with what it has.
    Reasoning blocks ride along on each assistant message so the model's plan survives tool rounds.

    Advice is challenged before it is written. With its first lookups the model is told which evidence is
    still missing and which questions the answer must survive, so it writes the answer once. A draft is held
    back, and the model answers again with the tools still available, when it still lacks that evidence, came
    without any lookup, or was written without thinking. That happens at most twice. If anything goes wrong
    after that, the last draft held is sent.

    turn_timeout_s is the soft limit: no more tools. hard_stop_s is the real end. Whatever is still
    running then is cut, and the held draft, or else the lookups that finished, make the answer.
    """
    stop = _HardStop(cfg.hard_stop_s)
    checker = finaliser or IdentityFinaliser()
    counters = TurnCounters()
    seen: dict[str, ToolResult] = {}
    ran: list[tuple[ToolCall, ToolResult]] = []
    deadline = monotonic() + cfg.turn_timeout_s
    ctx.figures.clear()
    ctx.figures.update(figures_in_text(context_text(context)))
    # Read before this turn adds anything, so an unchecked draft never counts as a source.
    earlier = earlier_evidence(messages)
    for past in earlier:
        ctx.figures.update(collect_numbers(past.data)[2])
    yield StatusEvent(phase="thinking")
    draft = ""
    failed: LoopFailed | None = None
    finish_reason: str | None = None
    answered = False
    held: str | None = None
    reviews = 0
    briefed: set[Decision] = set()
    question = _question_text(messages)
    names_player = _names_player(question, messages, context)
    cut: str | None = None
    while counters.rounds < cfg.max_rounds:
        force = (
            counters.tool_calls >= cfg.max_tool_calls
            or counters.invalid_streak >= 2
            or monotonic() > deadline - 10
            or counters.usage.input_tokens > cfg.turn_input_token_cap
        )
        call_messages = messages
        if force:
            call_messages = [*messages, Message(role="user", content=FORCE_FINAL_INSTRUCTION)]
        round_no = counters.rounds + 1
        asked_at = monotonic()
        streamed = _Round(
            llm,
            call_messages,
            tools=None if force else tools.specs(),
            cfg=cfg,
            round_no=round_no,
            attempt=1,
            stop=stop,
        )
        kind = (
            decision_kind(ran, question, names_player=names_player, has_history=bool(earlier))
            if cfg.review_advice and reviews < 2
            else None
        )
        missing = missing_lenses(kind, ran, has_tool=tools.has) if kind is not None else []
        can_review = (
            kind is not None
            and not force
            and counters.rounds + 2 <= cfg.max_rounds
            and monotonic() < deadline - cfg.review_min_seconds
        )
        reviewable = can_review and (kind not in briefed or bool(missing))
        unshown: list[MessageDelta] = []
        async for delta in streamed:
            # A draft that may still be sent back is not shown until it is known to stand.
            if can_review:
                unshown.append(delta)
            else:
                yield delta
        if streamed.cut:
            cut = "model call"
            break
        if streamed.error is not None and held is not None:
            logger.warning("chat review failed, sending the draft: %s", streamed.error)
            draft = held
            answered = True
            break
        if streamed.error is not None:
            from fplcore.chat.model import LlmError

            exc = streamed.error
            logger.warning("chat model call failed: %s", exc)
            retryable = isinstance(exc, LlmError) and exc.retryable
            code = "CAPPED" if isinstance(exc, LlmError) and exc.status == 429 else "UNAVAILABLE"
            if ran and force:
                draft = ""
                answered = True
                break
            failed = LoopFailed(
                code=code,
                message="Chat is unavailable right now. Your Team page still works.",
                retryable=retryable,
                usage=counters.usage,
                rounds=counters.rounds,
                tool_call_count=counters.tool_calls,
            )
            break
        turn = streamed.turn
        if turn is None:
            failed = LoopFailed(
                code="UNAVAILABLE",
                message="Chat is unavailable right now. Your Team page still works.",
                retryable=True,
                usage=counters.usage,
                rounds=counters.rounds,
                tool_call_count=counters.tool_calls,
            )
            break
        counters.rounds += 1
        counters.usage.add(turn.usage)
        _log_model_call(turn_id, round_no, turn, monotonic() - asked_at)
        reviewable = reviewable or (can_review and _written_without_thinking(turn, cfg))
        if not reviewable:
            for delta in unshown:
                yield delta
        if reviewable and kind is not None and not turn.tool_calls and turn.text.strip():
            held = turn.text
            note = (
                gap_message(kind, missing)
                if kind in briefed and missing
                else review_message(kind, missing, free_transfers=context.free_transfers)
            )
            briefed.add(kind)
            reviews += 1
            messages.append(turn.as_assistant_message(turn_index=None))
            messages.append(Message(role="user", content=note))
            yield StatusEvent(phase="checking")
            continue
        if force or not turn.tool_calls:
            draft = turn.text if turn.text.strip() else held or turn.text
            finish_reason = turn.finish_reason
            if turn.finish_reason == "length":
                draft = _shorten(draft)
            # A reasoning model can spend the whole output budget thinking. That is not an answer.
            answered = bool(draft.strip()) or force
            break
        messages.append(turn.as_assistant_message(turn_index=None))
        yield StatusEvent(phase="tool")
        for call in turn.tool_calls:
            yield ToolStart(call_id=call.id, name=call.name, label=tool_label(call.name, call.arguments))
        tools_started = monotonic()
        ended = await _finish_by(
            [
                tools.execute(
                    call,
                    ctx,
                    seen,
                    counters,
                    turn_id=turn_id,
                    round_no=round_no,
                    model=turn.model or cfg.model or None,
                )
                for call in turn.tool_calls
            ],
            stop.answer_by,
            stop.grace,
        )
        logger.info("chat lookups turn=%s round=%s s=%.1f", turn_id, round_no, monotonic() - tools_started)
        tool_messages: list[Message] = []
        invalid = True
        unfinished: list[str] = []
        for call, task in zip(turn.tool_calls, ended, strict=True):
            if task is None:
                unfinished.append(call.name)
                yield ToolEnd(call_id=call.id, ok=False, ms=int((monotonic() - tools_started) * 1000))
                continue
            result = task.result()
            ran.append((call, result))
            if result.ok:
                ctx.figures.update(collect_numbers(result.data)[2])
            yield ToolEnd(call_id=call.id, ok=result.ok, ms=result.duration_ms, summary=_summary(result))
            message = Message(
                role="tool",
                content=result.to_model_text(),
                tool_call_id=call.id,
                name=call.name,
            )
            messages.append(message)
            tool_messages.append(message)
            if result.ok or (result.error and result.error.code not in INVALID_CODES):
                invalid = False
        if unfinished:
            # Not saved: a stored round needs a result for every call, and these never came.
            cut = "tools " + ", ".join(unfinished)
            break
        if invalid:
            counters.invalid_streak += 1
        else:
            counters.invalid_streak = 0
        if on_round is not None:
            [saved] = await _finish_by(
                [on_round(turn.as_assistant_message(), tool_messages)], stop.answer_by, stop.grace
            )
            if saved is None:
                cut = "saving the round"
                break
            saved.result()
        if cfg.review_advice:
            # The lookups can show that the question is a bigger one than it looked, so ask again each round.
            kind = decision_kind(ran, question, names_player=names_player, has_history=bool(earlier))
            if kind is not None and kind not in briefed:
                briefed.add(kind)
                missing = missing_lenses(kind, ran, has_tool=tools.has)
                messages.append(
                    Message(role="user", content=brief_message(kind, missing, free_transfers=context.free_transfers))
                )
        yield StatusEvent(phase="thinking")
    if failed is None and not answered and cut is None:
        # The round budget ran out, or the model returned no visible text. One last pass with the
        # tools taken away turns what was gathered into an answer.
        async for event in _forced_answer(
            llm,
            messages,
            cfg=cfg,
            counters=counters,
            round_no=counters.rounds + 1,
            stop=stop,
        ):
            if isinstance(event, _Forced):
                cut = "final model call" if event.cut else None
                draft = event.text if event.text.strip() else held or event.text
                finish_reason = event.finish_reason or finish_reason
            else:
                yield event
    if cut is not None:
        logger.warning("chat hard stop at %.1fs, cut: %s", monotonic() - stop.started, cut)
        # Half an answer is never sent. The held draft is whole, and is still checked below.
        draft = held or ""
        if not draft and not any(result.ok for _, result in ran):
            failed = LoopFailed(
                code="TIMEOUT",
                message="That took too long. Try again, or ask a narrower question.",
                retryable=True,
                usage=counters.usage,
                rounds=counters.rounds,
                tool_call_count=counters.tool_calls,
            )
    if failed is not None:
        yield failed
        return
    corpus = _corpus(
        context,
        ran,
        earlier=earlier,
        canary=canary,
        prompt_text=prompt_text,
        user_text=_question_text(messages),
    )
    yield StatusEvent(phase="checking")
    if cut is not None and not draft:
        final = _unchecked(corpus, "hard_stop", cut)
    else:
        [checked] = await _finish_by(
            [checker.finalise(draft, llm=llm, cfg=cfg, corpus=corpus)], stop.check_by, stop.grace
        )
        if checked is None:
            logger.warning("chat hard stop at %.1fs, cut: grounding check", monotonic() - stop.started)
            final = _unchecked(corpus, "finaliser", "timed out")
        else:
            try:
                final = checked.result()
            except Exception:
                final = _unchecked(corpus, "finaliser", "failed")
    counters.usage.input_tokens += final.extra_input_tokens
    counters.usage.output_tokens += final.extra_output_tokens
    text = speak_as_advice(drop_data_stamp(final.text)) or final.text
    yield LoopFinished(
        text=text,
        grounding=final.grounding,
        citations=final.citations or parse_markup(text),
        tools_used=_tools_used(ran),
        data_as_of=_as_of([result for _, result in ran], context),
        flags=final.flags,
        usage=counters.usage,
        rounds=counters.rounds,
        tool_call_count=counters.tool_calls,
        repaired=final.repaired,
        disclaimers=final.disclaimers,
        finish_reason=finish_reason,
    )


def _written_without_thinking(turn: ModelTurn, cfg: ChatCfg) -> bool:
    """A reasoning model now and then skips its reasoning and thinks aloud in the answer instead."""
    if turn.tool_calls or cfg.reasoning_effort in {"", "none"}:
        return False
    return turn.usage.reasoning_tokens == 0 and not turn.reasoning_details


def _log_model_call(turn_id: int | None, round_no: int, turn: ModelTurn, seconds: float) -> None:
    """Where a slow answer spent its time. Counts only, never what was asked or answered."""
    logger.info(
        "chat model call turn=%s round=%s s=%.1f in=%s cached=%s out=%s reasoning=%s tools=%s tier=%s",
        turn_id,
        round_no,
        seconds,
        turn.usage.input_tokens,
        turn.usage.cached_tokens,
        turn.usage.output_tokens,
        turn.usage.reasoning_tokens,
        len(turn.tool_calls),
        turn.service_tier,
    )


def _unchecked(corpus: Corpus, check: str, detail: str) -> Finalised:
    """No draft could be checked, so the answer is built from the lookups alone."""
    return Finalised(
        text=corpus.fallback_text,
        grounding="fallback",
        citations=[],
        flags=[{"check": check, "detail": detail}],
        repaired=True,
    )


@dataclass
class _Forced:
    text: str
    finish_reason: str | None
    cut: bool = False


async def _forced_answer(
    llm: LlmLike,
    messages: list[Message],
    *,
    cfg: ChatCfg,
    counters: TurnCounters,
    round_no: int,
    stop: _HardStop,
) -> AsyncIterator[ChatEvent | _Forced]:
    """One answer pass with the tools taken away."""
    streamed = _Round(
        llm,
        [*messages, Message(role="user", content=FORCE_FINAL_INSTRUCTION)],
        tools=None,
        cfg=cfg,
        round_no=round_no,
        attempt=1,
        stop=stop,
    )
    async for delta in streamed:
        yield delta
    turn = streamed.turn
    if streamed.error is not None or turn is None:
        yield _Forced(text="", finish_reason=None, cut=streamed.cut)
        return
    counters.rounds += 1
    counters.usage.add(turn.usage)
    text = _shorten(turn.text) if turn.finish_reason == "length" else turn.text
    yield _Forced(text=text, finish_reason=turn.finish_reason)


def _shorten(text: str) -> str:
    clipped = text[:4000]
    stop = clipped.rfind(". ")
    if stop > 800:
        return clipped[: stop + 1] + " (shortened)"
    return clipped.rstrip() + " (shortened)" if len(text) > 4000 else text


def _question_text(messages: list[Message]) -> str:
    for message in reversed(messages):
        if message.role != "user" or message.content == FORCE_FINAL_INSTRUCTION:
            continue
        if message.content.startswith(("<context", BRIEF_MARK, REVIEW_MARK)):
            continue
        return message.content
    return ""


def _names_player(question: str, messages: list[Message], context: ContextView) -> bool:
    """Whether the question is about a player: one resolved onto the MENTIONED line, or one in the squad."""
    latest = next((m.content for m in reversed(messages) if m.role == "user" and m.content.startswith("<context")), "")
    if "\nMENTIONED: " in latest:
        return True
    asked = question.casefold()
    return any(len(name) > 3 and name.casefold() in asked for name in context.names.values())


def earlier_evidence(messages: list[Message]) -> list[ToolResult]:
    """Lookups from earlier questions that are still in the conversation, newest first.

    "Why did you pick him?" is answered from what was read last time, so those figures and players
    are as good a source as a fresh lookup. Results cleared to save space are no longer JSON and drop out.
    """
    found: list[ToolResult] = []
    for message in reversed(messages):
        if message.role != "tool":
            continue
        try:
            body = json.loads(message.content)
        except json.JSONDecodeError:
            continue
        if isinstance(body, dict) and body.get("ok") and isinstance(body.get("data"), dict):
            found.append(ToolResult(ok=True, data=body["data"], notes=list(body.get("notes") or [])))
    return found


def _corpus(
    context: ContextView,
    ran: list[tuple[ToolCall, ToolResult]],
    *,
    earlier: list[ToolResult],
    canary: str,
    prompt_text: str,
    user_text: str,
) -> Corpus:
    from fplcore.chat.guard import corpus_from_turn

    results = [result for _, result in ran]
    gws = {context.decision_gw} if context.decision_gw else set()
    if context.started_gw:
        gws.add(context.started_gw)
    return corpus_from_turn(
        context_text=context_text(context),
        context_ids=context.player_ids,
        names=dict(context.names),
        gws=gws,
        results=[*results, *earlier],
        canary=canary,
        prompt_text=prompt_text,
        fallback_text=fallback_from_results(results),
        user_text=user_text,
    )


def context_text(context: ContextView) -> str:
    from fplcore.chat.prompt import render_context

    return render_context(context)
