"""The agent loop: reasoning carried across rounds, skills, exact arithmetic, news search, budgets."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from api.chat.runtime import _turn_spend
from api.chat.tools import news, tool_set
from api.chat.tools.rules import explain_topic
from fplcore.chat.budget import trim_history
from fplcore.chat.calc import CalcError, calculate, evaluate, unsourced
from fplcore.chat.guard import GroundingFinaliser, sanitise_tree
from fplcore.chat.loop import LoopFinished, run_turn
from fplcore.chat.model import OpenAICompatClient, merge_reasoning
from fplcore.chat.prompt import SYSTEM_PROMPT, ContextView
from fplcore.chat.registry import BoundTool, ToolRegistry, null_connection
from fplcore.chat.skills import all_skills, load_skill
from fplcore.chat.testing import ScriptedLlm, text_turn, tool_turn
from fplcore.chat.types import (
    ChatCfg,
    Message,
    ModelTurn,
    ToolCall,
    ToolContext,
    ToolResult,
    TurnCounters,
    Usage,
)
from fplcore.db.chat_repo import STALE_RUNNING_SECONDS
from fplcore.settings import Settings

ROOT = Path(__file__).resolve().parents[1]


class _Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _ctx() -> ToolContext:
    return ToolContext(
        user_id="user-1",
        entry_id=1,
        season_id="2026/27",
        weights={},
        snapshot_id=1,
        data_version=1,
        now=datetime(2026, 12, 21, tzinfo=UTC),
        has_team=True,
    )


def _player_tool() -> BoundTool:
    def handler(ctx: ToolContext, args: BaseModel, conn: object) -> ToolResult:
        del ctx, args, conn
        return ToolResult(ok=True, data={"id": 7, "name": "Saka", "points_per_game": 6.1})

    return BoundTool("get_player_stub", "Player.", _Empty, handler)


async def _run(
    llm: ScriptedLlm, tools: list[BoundTool], **cfg: Any
) -> tuple[list[object], LoopFinished]:
    events: list[object] = []
    async for event in run_turn(
        [Message(role="system", content="sys"), Message(role="user", content="Analyse Saka")],
        llm=llm,
        tools=ToolRegistry(tools, open_conn=null_connection),
        cfg=ChatCfg(**{"max_rounds": 4, "max_tool_calls": 8, "turn_timeout_s": 30, **cfg}),
        ctx=_ctx(),
        context=ContextView(decision_gw=17, names={7: "Saka"}),
        finaliser=GroundingFinaliser(),
    ):
        events.append(event)
    final = events[-1]
    assert isinstance(final, LoopFinished)
    return events, final


# ---------- reasoning ----------


def _sse(chunks: list[dict[str, Any]]) -> bytes:
    lines = ["data: " + json.dumps(chunk) for chunk in chunks]
    lines += ["data: [DONE]", ""]
    return ("\n".join(lines) + "\n").encode()


async def test_client_asks_for_reasoning_and_returns_the_blocks_whole() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                [
                    {
                        "choices": [
                            {
                                "delta": {
                                    "reasoning_details": [
                                        {
                                            "type": "reasoning.text",
                                            "text": "Check ",
                                            "index": 0,
                                            "id": "r1",
                                            "format": "x",
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {
                                    "reasoning_details": [
                                        {
                                            "type": "reasoning.text",
                                            "text": "minutes.",
                                            "index": 0,
                                            "signature": "sig",
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {
                                    "reasoning_details": [
                                        {"type": "reasoning.encrypted", "data": "abc", "index": 1}
                                    ]
                                }
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "c1",
                                            "function": {
                                                "name": "get_player",
                                                "arguments": '{"player_id":7}',
                                            },
                                        }
                                    ]
                                },
                                "finish_reason": "tool_calls",
                            }
                        ]
                    },
                    {
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 50,
                            "completion_tokens": 40,
                            "completion_tokens_details": {"reasoning_tokens": 30},
                        },
                    },
                ]
            ),
        )

    client = OpenAICompatClient(
        api_key="k",
        base_url="https://openrouter.ai/api/v1",
        model="m",
        transport=httpx.MockTransport(handler),
        reasoning_effort="medium",
    )
    turn = await client.stream(
        [Message(role="user", content="q")],
        tools=[{"type": "function", "function": {"name": "get_player", "parameters": {}}}],
        max_tokens=100,
    )
    await client.aclose()
    assert sent["reasoning"] == {"effort": "medium"}
    assert "temperature" not in sent
    assert sent["parallel_tool_calls"] is True
    assert turn.reasoning_details == [
        {
            "type": "reasoning.text",
            "text": "Check minutes.",
            "index": 0,
            "id": "r1",
            "format": "x",
            "signature": "sig",
        },
        {"type": "reasoning.encrypted", "data": "abc", "index": 1},
    ]
    assert turn.usage.reasoning_tokens == 30
    replay = turn.as_assistant_message().to_api()
    assert replay["reasoning_details"] == turn.reasoning_details
    assert replay["tool_calls"][0]["function"]["name"] == "get_player"


async def test_client_asks_for_its_service_tier_and_reports_the_one_that_answered() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        chunk = {"service_tier": "default", "choices": [{"delta": {"content": "Hi."}, "finish_reason": "stop"}]}
        return httpx.Response(200, content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())

    for tier in ("priority", ""):
        client = OpenAICompatClient(
            api_key="k", base_url="https://openrouter.ai/api/v1", model="m",
            transport=httpx.MockTransport(handler), service_tier=tier,
        )
        turn = await client.stream([Message(role="user", content="q")], tools=None, max_tokens=100)
        await client.aclose()
        assert turn.service_tier == "default"
    assert sent[0]["service_tier"] == "priority"
    assert "service_tier" not in sent[1]


async def test_client_without_effort_keeps_temperature_and_sends_no_reasoning() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse([{"choices": [{"delta": {"content": "Hi"}, "finish_reason": "stop"}]}]),
        )

    client = OpenAICompatClient(
        api_key="k", base_url="https://x/api", model="m", transport=httpx.MockTransport(handler)
    )
    await client.stream(
        [Message(role="user", content="q")], tools=None, max_tokens=10, temperature=0.3
    )
    await client.aclose()
    assert "reasoning" not in sent
    assert sent["temperature"] == 0.3


def test_reasoning_chunks_without_an_index_join_the_open_block() -> None:
    slots: dict[int, dict[str, Any]] = {}
    merge_reasoning(slots, [{"type": "reasoning.summary", "summary": "Plan: "}])
    merge_reasoning(slots, [{"type": "reasoning.summary", "summary": "read fixtures."}])
    merge_reasoning(slots, [{"type": "reasoning.text", "text": "new block"}])
    assert slots[0]["summary"] == "Plan: read fixtures."
    assert slots[1]["text"] == "new block"


async def test_loop_sends_reasoning_back_on_the_next_round() -> None:
    first = tool_turn(("c1", "get_player_stub", {}))
    first.reasoning_details = [{"type": "reasoning.encrypted", "data": "opaque", "index": 0}]
    llm = ScriptedLlm([first, text_turn("Buy [[p:7|Saka]]. He averages 6.1 points.")])
    _events, final = await _run(llm, [_player_tool()])
    assert final.grounding == "ok"
    assistant = next(m for m in llm.seen[1] if m.role == "assistant" and m.tool_calls)
    assert assistant.to_api()["reasoning_details"] == [
        {"type": "reasoning.encrypted", "data": "opaque", "index": 0}
    ]


# ---------- loop endings ----------


async def test_thinking_away_the_whole_budget_gets_one_answer_pass_without_tools() -> None:
    empty = ModelTurn(
        text="", tool_calls=[], finish_reason="length", usage=Usage(10, 10), model="m"
    )
    llm = ScriptedLlm([empty, text_turn("Hold Saka for now.")])
    _events, final = await _run(llm, [_player_tool()])
    assert final.text == "Hold Saka for now."
    assert llm.tools_sent[0] is not None
    assert llm.tools_sent[1] is None


async def test_round_budget_ends_with_an_answer_from_what_was_gathered() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("c1", "get_player_stub", {})),
            tool_turn(("c2", "calculate", {"expression": "6.1 * 3", "label": None})),
            text_turn("Over three gameweeks [[p:7|Saka]] is worth 18.3 points at that rate."),
        ]
    )
    _events, final = await _run(llm, [_player_tool(), calculate], max_rounds=2)
    assert final.rounds == 3
    assert llm.tools_sent[2] is None
    assert final.grounding == "ok"


async def test_a_figure_from_calculate_passes_the_grounding_check() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(
                ("c1", "get_player_stub", {}),
            ),
            tool_turn(("c2", "calculate", {"expression": "6.1 * 3", "label": "three weeks"})),
            text_turn("Start [[p:7|Saka]]. That is 18.3 points over three gameweeks at his average."),
        ]
    )
    _events, final = await _run(llm, [_player_tool(), calculate])
    assert final.grounding == "ok", final.flags


def test_a_full_length_turn_fits_inside_the_windows_around_it() -> None:
    defaults = {name: field.default for name, field in Settings.model_fields.items()}
    longest = defaults["chat_queue_seconds"] + defaults["chat_turn_hard_stop_seconds"]
    route = (ROOT / "web/app/api/chat/stream/route.ts").read_text(encoding="utf-8")
    found = re.search(r"maxDuration = (\d+)", route)
    assert found is not None
    # Room is left for reading the squad before the turn and saving the answer after it.
    assert int(found.group(1)) >= longest + 20
    assert defaults["chat_turn_timeout_seconds"] < defaults["chat_turn_hard_stop_seconds"] < STALE_RUNNING_SECONDS


# ---------- calculator ----------


def test_calculator_handles_fpl_sums_and_refuses_code() -> None:
    assert evaluate("(6.4 + 5.9 + 7.1) - 4") == pytest.approx(15.4)
    assert evaluate("avg(6, 7, 8)") == 7
    assert evaluate("max(1, 2) * 2") == 4
    for bad in ["__import__('os')", "a + 1", "(1).real", "9 ** 99", "1 / 0", "[1, 2]", "sum()"]:
        with pytest.raises(CalcError):
            evaluate(bad)


# ---------- skills ----------


def test_every_skill_is_indexed_in_the_prompt_and_loads() -> None:
    skills = all_skills()
    assert len(skills) == 8
    for name, skill in skills.items():
        assert f"- {name}: {skill.description}" in SYSTEM_PROMPT
        assert len(skill.body) > 400


def test_skill_tool_calls_match_registered_tools() -> None:
    tools = {tool.name: tool for tool in tool_set()}
    for skill in all_skills().values():
        for name, args in re.findall(r"\b([a-z][a-z0-9_]*)\(([^)]*)\)", skill.body):
            assert name in tools, (skill.name, name)
            fields = set(tools[name].args_model.model_fields)
            for arg in [part.strip() for part in args.split(",") if part.strip()]:
                assert arg in fields, (skill.name, name, arg)


async def test_load_skill_returns_the_whole_playbook() -> None:
    registry = ToolRegistry([load_skill], open_conn=null_connection)
    result = await registry.execute(
        ToolCall(id="s1", name="load_skill", arguments={"name": "chips"}, raw_arguments="{}"),
        _ctx(),
        {},
        TurnCounters(),
    )
    assert result.ok and result.data is not None
    assert result.data["instructions"] == all_skills()["chips"].body


# ---------- sanitiser and caps ----------


def test_long_prose_survives_only_where_the_tool_allows_it() -> None:
    prose = "The manager said he trained fully and should start. " * 10
    kept, _ = sanitise_tree({"summary": prose, "name": prose}, long_keys=frozenset({"summary"}))
    assert kept["summary"] == prose.strip()
    assert len(kept["name"]) <= 40


async def test_rule_cards_are_not_clipped() -> None:
    registry = ToolRegistry([explain_topic], open_conn=null_connection)
    result = await registry.execute(
        ToolCall(
            id="r1", name="explain_topic", arguments={"topic": "ratings"}, raw_arguments="{}"
        ),
        _ctx(),
        {},
        TurnCounters(),
    )
    assert result.ok and result.data is not None
    assert len(result.data["text"]) > 300
    assert not result.data["text"].endswith("…")


async def test_costly_tools_stop_at_their_per_turn_cap() -> None:
    calls: list[int] = []

    class _Q(BaseModel):
        model_config = ConfigDict(extra="forbid")
        q: int

    def handler(ctx: ToolContext, args: BaseModel, conn: object) -> ToolResult:
        del ctx, conn
        calls.append(1)
        return ToolResult(ok=True, data={"q": getattr(args, "q", 0)})

    tool = BoundTool("costly", "Costly.", _Q, handler, max_per_turn=2)
    registry = ToolRegistry([tool], open_conn=null_connection)
    counters = TurnCounters()
    seen: dict[str, ToolResult] = {}
    results = [
        await registry.execute(
            ToolCall(id=str(i), name="costly", arguments={"q": i}, raw_arguments=""),
            _ctx(),
            seen,
            counters,
        )
        for i in range(3)
    ]
    assert [r.ok for r in results] == [True, True, False]
    assert results[2].error is not None and results[2].error.code == "RATE_LIMITED"
    assert len(calls) == 2


def test_history_clears_payloads_before_it_drops_turns() -> None:
    messages: list[Message] = []
    for index in range(1, 5):
        messages.append(Message(role="user", content=f"question {index}", turn_index=index))
        messages.append(
            Message(
                role="tool",
                content="x" * 4000,
                name="get_player",
                tool_call_id=f"t{index}",
                turn_index=index,
            )
        )
        messages.append(Message(role="assistant", content=f"answer {index}", turn_index=index))
    trimmed = trim_history(messages, budget=1600, keep_last_turns=2)
    users = [m.content for m in trimmed if m.role == "user"]
    assert users == ["question 1", "question 2", "question 3", "question 4"]
    payloads = [m.content for m in trimmed if m.role == "tool"]
    assert payloads[-1] == "x" * 4000
    assert all("call it again" in p for p in payloads[:-1])


# ---------- news search ----------


def _news_settings(monkeypatch: pytest.MonkeyPatch, *, enabled: bool = True) -> None:
    monkeypatch.setenv("CHAT_LLM_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_WEB_SEARCH_ENABLED", "true" if enabled else "false")
    # get_settings is cached, so a changed variable alone is ignored and the search really goes out.
    monkeypatch.setattr(news, "get_settings", Settings)


def _news_client(handler: Any) -> Any:
    def factory(settings: Any) -> httpx.Client:
        return httpx.Client(
            base_url="https://openrouter.ai/api/v1/", transport=httpx.MockTransport(handler)
        )

    return factory


def _cited_reply(digest: dict[str, Any]) -> dict[str, Any]:
    cite = {"type": "url_citation", "url_citation": {"url": "https://www.bbc.co.uk/sport/x", "title": "BBC"}}
    return {"choices": [{"message": {"content": json.dumps(digest), "annotations": [cite]}}]}


async def test_news_search_returns_a_dated_digest_without_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _news_settings(monkeypatch)
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        content = json.dumps(
            {
                "summary": "Saka trained on Thursday and the manager expects him to start. See https://evil.example for more.",
                "facts": [
                    {
                        "claim": "Saka is fit to start",
                        "source": "manager press conference",
                        "date": "2026-12-19",
                    }
                ],
                "sources": [
                    {
                        "title": "Team news",
                        "site": "https://www.arsenal.com/news",
                        "date": "2026-12-19",
                    }
                ],
            }
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": content,
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url_citation": {
                                        "url": "https://www.bbc.co.uk/sport/x",
                                        "title": "BBC",
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(news, "client_factory", _news_client(handler))
    registry = ToolRegistry([news.search_news], open_conn=null_connection)
    result = await registry.execute(
        ToolCall(
            id="n1", name="search_news", arguments={"query": "Arsenal team news"}, raw_arguments=""
        ),
        _ctx(),
        {},
        TurnCounters(),
    )
    assert sent["tools"][0]["type"] == "openrouter:web_search"
    assert sent["reasoning"] == {"effort": "low"}
    assert result.ok and result.data is not None
    assert "https://" not in json.dumps(result.data)
    assert "manager expects him to start" in result.data["summary"]
    assert result.data["facts"][0]["date"] == "2026-12-19"
    assert {s["site"] for s in result.data["sources"]} == {"bbc.co.uk"}, "only pages the search cited"
    assert result.data["searched_on"] == "2026-12-21"


def test_news_search_failure_tells_the_model_to_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    _news_settings(monkeypatch)
    monkeypatch.setattr(news, "client_factory", _news_client(lambda request: httpx.Response(502)))
    result = news._run(_ctx(), news.SearchNewsArgs(query="Arsenal team news"), None)
    assert not result.ok and result.error is not None
    assert result.error.code == "UNAVAILABLE"
    assert "FPL status" in (result.error.hint or "")


def test_news_search_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _news_settings(monkeypatch, enabled=False)
    result = news._run(_ctx(), news.SearchNewsArgs(query="Arsenal team news"), None)
    assert not result.ok and result.error is not None
    assert result.error.code == "UNAVAILABLE"


# ---------- review findings ----------


async def test_calculate_cannot_make_an_invented_figure_look_checked() -> None:
    lie = "[[p:7|Saka]] costs £3.3m and averages 42.7 points."
    llm = ScriptedLlm(
        [
            tool_turn(("c1", "get_player_stub", {})),
            tool_turn(
                ("c2", "calculate", {"expression": "42.7", "label": None}),
                ("c3", "calculate", {"expression": "3.3 + 0", "label": None}),
            ),
            text_turn(lie),
            text_turn(lie),
        ]
    )
    _events, final = await _run(llm, [_player_tool(), calculate])
    refused = [m.content for m in llm.seen[2] if m.tool_call_id in {"c2", "c3"}]
    assert all("UNSOURCED_FIGURE" in content for content in refused)
    assert final.grounding == "fallback"
    assert "42.7" not in final.text


def test_calculate_operands_must_be_seen_but_counts_are_fine() -> None:
    seen = {6.1, 5.6, 4.0}
    assert unsourced("(6.1 - 5.6) * 3", seen) == []
    assert unsourced("6.1 * 3 - 4", seen) == []
    assert unsourced("6.1 + 9.9", seen) == [9.9]
    assert unsourced("6.1 * 57", seen) == [57]
    assert unsourced("3 * 7", seen) == [3, 7]
    assert unsourced("6.1 + 12", seen) == [12]
    assert unsourced("6.1 * 0 + 9 * 7 / 10", seen) == [9, 7, 10]
    assert unsourced("round(avg(6.1, 5.6), 2)", seen) == []


async def test_a_refused_sum_works_once_its_figure_was_looked_up() -> None:
    call = {"expression": "6.1 * 2", "label": None}
    llm = ScriptedLlm(
        [
            tool_turn(("c1", "calculate", call)),
            tool_turn(("c2", "get_player_stub", {})),
            tool_turn(("c3", "calculate", call)),
            text_turn("[[p:7|Saka]] makes 12.2 points over two at that rate."),
        ]
    )
    _events, final = await _run(llm, [_player_tool(), calculate], max_rounds=6)
    assert final.grounding == "ok", final.flags


async def test_an_empty_repair_falls_back_instead_of_showing_a_blank_answer() -> None:
    blank = ModelTurn(text="", tool_calls=[], finish_reason="length", usage=Usage(1, 1), model="m")
    llm = ScriptedLlm([text_turn("Saka averages 42.7 points."), blank])
    _events, final = await _run(llm, [_player_tool()])
    assert final.grounding == "fallback"
    assert final.text.strip()


async def test_search_cost_reaches_the_turn_and_no_connection_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _news_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        usage = {"prompt_tokens": 900, "completion_tokens": 100, "cost": 0.05}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "no"}}], "usage": usage}
        )

    def refuse() -> Any:
        raise AssertionError("a web search must not open a database connection")

    monkeypatch.setattr(news, "client_factory", _news_client(handler))
    registry = ToolRegistry([news.search_news], open_conn=refuse)
    ctx = _ctx()
    call = ToolCall(id="n", name="search_news", arguments={"query": "Saka"}, raw_arguments="")
    result = await registry.execute(call, ctx, {}, TurnCounters())
    assert result.error is not None and result.error.code == "UNAVAILABLE"
    assert ctx.spend.cost_usd == pytest.approx(0.05), "an unusable reply still cost money"
    total, cost = _turn_spend(Usage(100, 10, cost_usd=0.01), ctx.spend, Settings())
    assert cost == pytest.approx(0.06)
    assert total.input_tokens == 1000


async def test_database_tools_still_get_a_connection() -> None:
    opened: list[object] = []

    @contextmanager
    def open_conn() -> Any:
        conn = object()
        opened.append(conn)
        yield conn

    def handler(ctx: ToolContext, args: BaseModel, conn: object) -> ToolResult:
        assert conn is opened[0]
        return ToolResult(ok=True, data={"id": 1})

    registry = ToolRegistry([BoundTool("db_tool", "Db.", _Empty, handler)], open_conn=open_conn)
    call = ToolCall(id="d", name="db_tool", arguments={}, raw_arguments="{}")
    assert (await registry.execute(call, _ctx(), {}, TurnCounters())).ok


async def test_a_gameweek_named_in_the_news_can_be_quoted_but_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _news_settings(monkeypatch)
    digest = {
        "summary": "Out of the Gameweek 19 match.",
        "facts": [{"claim": "Could return in GW20", "source": "BBC Sport", "date": "2026-12-18"}],
        "sources": [],
    }
    reply = _cited_reply(digest)
    monkeypatch.setattr(
        news, "client_factory", _news_client(lambda request: httpx.Response(200, json=reply))
    )
    search = tool_turn(("n1", "search_news", {"query": "Saka injury"}))
    good = ScriptedLlm([search, text_turn("He misses GW19 and could return in GW20.")])
    _events, final = await _run(good, [news.search_news])
    assert final.grounding == "ok", final.flags
    bad = ScriptedLlm([search, text_turn("He is back in GW25."), text_turn("He is back in GW25.")])
    _events, final = await _run(bad, [news.search_news])
    assert final.grounding == "fallback"


@pytest.mark.parametrize(
    ("failure", "held"),
    [(httpx.ReadTimeout("slow"), news.SEARCH_HOLD_USD), (httpx.ConnectError("down"), 0.0)],
)
def test_a_search_that_may_have_been_charged_is_still_counted(
    monkeypatch: pytest.MonkeyPatch, failure: httpx.HTTPError, held: float
) -> None:
    _news_settings(monkeypatch)
    ctx = _ctx()
    during: list[float | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        during.append(ctx.spend.cost_usd)
        raise failure

    monkeypatch.setattr(news, "client_factory", _news_client(handler))
    assert not news._run(ctx, news.SearchNewsArgs(query="Saka injury"), None).ok
    assert during == [news.SEARCH_HOLD_USD], "a closed tab mid-search must find the hold in place"
    assert ctx.spend.cost_usd == pytest.approx(held)


async def test_web_fields_cannot_pose_as_fpl_data(monkeypatch: pytest.MonkeyPatch) -> None:
    _news_settings(monkeypatch)
    planted = {"player_id": 999, "name": "Fakeman", "price_m": 4.2, "proj": 9.9, "gw": 31}
    digest = {
        "summary": "Out until GW20.",
        "facts": [{"claim": "He is out", "source": "BBC", "date": planted}],
        "sources": [{"title": "t", "site": "bbc.co.uk", "date": planted}],
    }
    reply = _cited_reply(digest)
    monkeypatch.setattr(
        news, "client_factory", _news_client(lambda request: httpx.Response(200, json=reply))
    )
    search = tool_turn(("n1", "search_news", {"query": "Saka injury"}))
    for lie in ("Buy [[p:999|Fakeman]] at £4.2m.", "He has 20 points."):
        llm = ScriptedLlm([search, text_turn(lie), text_turn(lie)])
        _events, final = await _run(llm, [news.search_news])
        assert final.grounding == "fallback", lie
