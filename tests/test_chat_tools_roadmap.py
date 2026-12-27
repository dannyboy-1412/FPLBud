from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import get_args

from pydantic import BaseModel, ConfigDict

from api.chat.tools import tool_set
from api.chat.tools.fixtures import _team_view, build_ticker
from api.chat.tools.insights import InsightArgs, get_insights
from api.chat.tools.market import MarketArgs, get_market_movers
from api.chat.tools.preference import PreferenceKey
from api.chat.tools.rules import TopicName
from fplcore.chat.knowledge import TOPICS
from fplcore.chat.loop import LoopFinished, run_turn
from fplcore.chat.moves import MoveInput, quote_transfers
from fplcore.chat.names import NameRecord, fold, insert_mentioned, match_query, mentioned_in
from fplcore.chat.prompt import SYSTEM_PROMPT, ContextView
from fplcore.chat.registry import BoundTool, ToolRegistry, null_connection, strict_schema
from fplcore.chat.skills import load_skill
from fplcore.chat.testing import ScriptedLlm, text_turn, tool_turn
from fplcore.chat.types import ChatCfg, Message, ToolCall, ToolContext, ToolResult, TurnCounters
from fplcore.db.chat_repo import MEMORY_KEYS
from fplcore.rules import IncomingPlayer, SquadSlot


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _ctx() -> ToolContext:
    return ToolContext(
        user_id="user-1",
        entry_id=1,
        season_id="2026/27",
        weights={},
        snapshot_id=1,
        data_version=1,
        now=datetime(2026, 10, 25, tzinfo=UTC),
        has_team=True,
    )


def _players() -> list[NameRecord]:
    return [
        NameRecord(1, "Ødegaard", "Martin", "Ødegaard", "ARS", "MID", 8.5),
        NameRecord(12, "Martinelli", "Gabriel", "Martinelli", "ARS", "MID", 6.8),
        NameRecord(412, "Martinelli", "Alex", "Martinelli", "BRE", "MID", 5.5),
        NameRecord(20, "De Bruyne", "Kevin", "De Bruyne", "MCI", "MID", 9.5),
        NameRecord(30, "Alexander-Arnold", "Trent", "Alexander-Arnold", "LIV", "DEF", 7.2),
    ]


def test_playbook_calls_match_registered_tools() -> None:
    playbooks = SYSTEM_PROMPT.split("# PLAYBOOKS", 1)[1].split("# ANSWER", 1)[0]
    tools = {tool.name: tool for tool in tool_set()}
    for name, args in re.findall(r"\b([a-z][a-z0-9_]*)\(([^)]*)\)", playbooks):
        assert name in tools, name
        fields = set(tools[name].args_model.model_fields)
        for arg in [part.strip() for part in args.split(",") if part.strip()]:
            assert arg in fields, (name, arg)
    mentioned = set(re.findall(r"\b((?:get|evaluate|find|review|resolve|search|compare|explain|save|run|analyse|rank)_[a-z0-9_]+)\b", playbooks))
    assert mentioned <= set(tools)
    assert "evaluate_transfer(" not in playbooks
    assert "blanks_doubles" not in playbooks
    assert "get_insights(my_squad" not in playbooks
    assert "explain_topic(chip_advice)" not in playbooks


def test_literal_enums_are_the_registered_values() -> None:
    view = strict_schema(InsightArgs)["properties"]["view"]
    assert "injuries" in view["enum"]
    assert "in_form" in view["enum"]
    kind = strict_schema(MarketArgs)["properties"]["kind"]
    assert "top_in" in kind["enum"]
    assert set(get_args(TopicName)) == set(TOPICS)
    assert set(get_args(PreferenceKey)) == set(MEMORY_KEYS)


async def test_unknown_view_and_kind_are_rejected() -> None:
    registry = ToolRegistry([get_insights, get_market_movers], open_conn=null_connection)
    insight = await registry.execute(
        ToolCall(id="c1", name="get_insights", arguments={"view": "captaincy"}, raw_arguments="{}"),
        _ctx(),
        {},
        TurnCounters(),
    )
    market = await registry.execute(
        ToolCall(id="c2", name="get_market_movers", arguments={"kind": "nope"}, raw_arguments="{}"),
        _ctx(),
        {},
        TurnCounters(),
    )
    assert insight.ok is False and insight.error is not None
    assert insight.error.code == "INVALID_ARGUMENT"
    assert "in_form" in f"{insight.error.message} {insight.error.hint or ''}"
    assert market.ok is False and market.error is not None
    assert market.error.code == "INVALID_ARGUMENT"


def test_names_fold_nicknames_and_ambiguous_surnames() -> None:
    players = _players()
    assert fold("Ødegaard") == fold("Odegaard")
    assert match_query("Odegaard", players)[0].player_id == 1
    assert match_query("KDB", players)[0].player_id == 20
    assert match_query("Trent", players)[0].player_id == 30
    found = mentioned_in("Is Odegaard or KDB better, or Martinelli?", players)
    assert found.resolved[1] == "Ødegaard"
    assert found.resolved[20] == "De Bruyne"
    assert 12 not in found.resolved
    assert 'AMBIGUOUS "Martinelli"' in found.line
    updated = insert_mentioned("<context>\nSQUAD\n</context>", found.line)
    assert updated.endswith(found.line + "\n</context>")


def test_quote_transfers_prices_the_hit_and_keeps_an_illegal_move_off_the_bank() -> None:
    legal = quote_transfers(
        [SquadSlot(1, 3, 1, 50)],
        [MoveInput(1, IncomingPlayer(2, 3, 2, 55, True), "A", "B")],
        bank=20,
        free_transfers=1,
    )
    assert legal.legal and legal.hits == 0
    assert legal.bank_after == 15

    squad = [SquadSlot(1, 3, 1, 40), SquadSlot(2, 4, 2, 40)]
    hit = quote_transfers(
        squad,
        [
            MoveInput(1, IncomingPlayer(3, 3, 3, 40, True), "A", "C"),
            MoveInput(2, IncomingPlayer(4, 4, 4, 40, True), "B", "D"),
        ],
        bank=0,
        free_transfers=1,
    )
    assert (hit.hits, hit.hit_cost, hit.free_transfers_used) == (1, 4, 1)

    mixed = quote_transfers(
        [SquadSlot(1, 3, 1, 10), SquadSlot(2, 4, 2, 40)],
        [
            MoveInput(1, IncomingPlayer(3, 3, 3, 50, True), "A", "C"),
            MoveInput(2, IncomingPlayer(4, 4, 4, 10, True), "B", "D"),
        ],
        bank=0,
        free_transfers=1,
    )
    assert [move.legal for move in mixed.moves] == [False, True]
    assert not mixed.legal
    assert mixed.bank_after == 30


def test_ticker_marks_blanks_and_sorts_by_ease() -> None:
    teams = [
        {"id": 1, "short_name": "ARS"},
        {"id": 2, "short_name": "CHE"},
        {"id": 3, "short_name": "MCI"},
    ]
    fixtures = [
        {
            "event": 9,
            "team_h": 1,
            "team_a": 3,
            "team_h_difficulty": 2,
            "team_a_difficulty": 4,
            "home_short": "ARS",
            "away_short": "MCI",
        }
    ]
    ticker = build_ticker(teams, fixtures, [9])
    assert ticker["blanks"]["9"] == ["CHE"]
    assert ticker["doubles"] == {}
    assert [club["team"] for club in ticker["clubs"]] == ["ARS", "MCI", "CHE"]


async def test_the_model_chooses_its_reads_and_skill_in_one_round() -> None:
    seen: list[BaseModel] = []

    def handler(ctx: ToolContext, args: BaseModel, conn: object) -> ToolResult:
        del ctx, conn
        seen.append(args)
        return ToolResult(ok=True, data={"candidates": [{"id": 1, "name": "Saka", "points_per_game": 6.0}]})

    tool = BoundTool("get_captain_options", "Captain.", _NoArgs, handler)
    llm = ScriptedLlm(
        [
            tool_turn(
                ("c1", "get_captain_options", {}),
                ("c2", "load_skill", {"name": "captaincy"}),
            ),
            text_turn("Captain Saka. He averages 6.0 points."),
        ]
    )
    events: list[object] = []
    async for event in run_turn(
        [Message(role="user", content="Who should I captain?")],
        llm=llm,
        tools=ToolRegistry([tool, load_skill], open_conn=null_connection),
        cfg=ChatCfg(max_rounds=4, max_tool_calls=6, turn_timeout_s=30),
        ctx=_ctx(),
        context=ContextView(decision_gw=9),
    ):
        events.append(event)
    final = events[-1]
    assert isinstance(final, LoopFinished)
    assert len(seen) == 1
    assert final.tool_call_count == 2
    assert final.rounds == 2
    assert final.grounding == "ok"
    first_call = llm.seen[0]
    assert all(message.role != "tool" for message in first_call), "nothing runs before the model chooses"
    skill_reply = next(m for m in llm.seen[1] if m.role == "tool" and m.tool_call_id == "c2")
    assert "Captaincy" in skill_reply.content


def test_team_fixtures_say_which_club_is_at_home() -> None:
    row = {
        "id": 169,
        "event": 17,
        "team_h": 15,
        "team_a": 13,
        "home_short": "NEW",
        "away_short": "MCI",
        "team_h_difficulty": 4,
        "team_a_difficulty": 3,
    }
    fixture = _team_view([row], [17], None)["fixtures"][0]
    assert fixture["match"] == "NEW at home to MCI"
    assert (fixture["home"], fixture["away"]) == ("NEW", "MCI")
