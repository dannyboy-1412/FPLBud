"""The agent never sees an expected points number: not in a tool, a description, a prompt, a playbook or a thread."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest

from api.chat.history import prompt_messages
from api.chat.tools import tool_set
from fplcore.chat.knowledge import TOPICS
from fplcore.chat.prompt import SYSTEM_PROMPT, ContextView, SquadRow, render_context
from fplcore.chat.registry import strict_schema
from fplcore.chat.skills import all_skills
from fplcore.chat.types import ToolContext
from fplcore.forecasts import FORECAST_KEYS

_WORDS = re.compile(r"\bproj\w*|expected points|\bxpts?\b|optimis|\bsolver", re.IGNORECASE)
_REMOVED = {"get_plan_suggestions", "run_transfer_optimiser", "find_replacements"}


def _keys(node: Any) -> set[str]:
    if isinstance(node, dict):
        return set(node).union(*(_keys(value) for value in node.values()))
    if isinstance(node, list):
        return set().union(*(_keys(value) for value in node))
    return set()


def test_no_tool_offers_or_describes_a_forecast() -> None:
    tools = tool_set()
    assert not _REMOVED & {tool.name for tool in tools}
    for tool in tools:
        schema = json.dumps(strict_schema(tool.args_model))
        for text in (tool.name, tool.description, schema):
            # Rules text can be asked for by topic; nothing else may name a forecast.
            assert not _WORDS.search(text), (tool.name, text)


def test_playbooks_and_the_pinned_context_name_no_forecast_and_no_removed_tool() -> None:
    view = ContextView(
        decision_gw=17, has_team=True, starters=[SquadRow(7, "Isak", "LIV", "FWD", 9.2, "a")], captain_id=7
    )
    texts = {name: skill.body for name, skill in all_skills().items()} | {"context": render_context(view)}
    for name, text in texts.items():
        assert not _WORDS.search(text), (name, _WORDS.search(text))
    everything = SYSTEM_PROMPT + "".join(texts.values()) + json.dumps(TOPICS, default=str)
    assert not any(tool in everything for tool in _REMOVED)


def test_the_prompt_says_what_to_do_when_asked_for_expected_points() -> None:
    assert "does not forecast points" in SYSTEM_PROMPT or "doesn't forecast points" in SYSTEM_PROMPT
    assert "projections" not in TOPICS and "ratings" in TOPICS


def test_old_threads_are_replayed_without_their_projections() -> None:
    old = json.dumps({"ok": True, "data": {"players": [{"id": 1, "name": "Isak", "proj": 4.4}]}, "notes": ["proj is x"]})
    rows = [
        {"role": "user", "content": "Is he good?", "turn_index": 1},
        {
            "role": "assistant", "content": None, "turn_index": 1,
            "tool_calls": [{"id": "a", "name": "get_player", "arguments": {}}],
        },
        {"role": "tool", "content": old, "tool_call_id": "a", "name": "get_player", "turn_index": 1},
        {"role": "assistant", "content": "Yes.", "turn_index": 1},
    ]
    messages, *_ = prompt_messages(
        canary="canary", view=ContextView(decision_gw=17), stored_context=None, history_rows=rows, history_budget=4000
    )
    replayed = "\n".join(message.content for message in messages if message.role == "tool")
    assert "Isak" in replayed and "proj" not in replayed


@pytest.mark.db
def test_no_tool_returns_a_forecast(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg
    from evals.chat.world.load import load_world
    from evals.chat.world.synthetic import ENTRY_ID, FROZEN_NOW, SEASON, USER_ID
    from psycopg.rows import dict_row

    monkeypatch.setattr("fplcore.projections.next_gw_id", lambda *_a, **_k: 9)
    ctx = ToolContext(
        user_id=USER_ID, entry_id=ENTRY_ID, season_id=SEASON, weights={}, snapshot_id=1, data_version=1,
        now=FROZEN_NOW or datetime(2026, 10, 25, tzinfo=UTC), has_team=True,
    )
    arguments: dict[str, dict[str, Any]] = {
        "get_my_team": {}, "get_best_lineup": {}, "get_captain_options": {}, "review_my_squad": {},
        "scout_my_squad": {}, "scout_targets": {"position": "MID"}, "search_players": {"query": "Isak"},
        "get_player": {"player_id": 15}, "analyse_player": {"player_id": 15},
        "compare_players": {"player_ids": [13, 15], "horizon": 3}, "analyse_matchup": {"team": "Newcastle"},
        "evaluate_transfers": {"moves": [{"out_player_id": 13, "in_player_id": 15}], "horizon": 3},
    }
    tools = {tool.name: tool for tool in tool_set()}
    with psycopg.connect(load_world(), row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        for name, args in arguments.items():
            tool = tools[name]
            result = tool.handler(ctx, tool.args_model.model_validate(args), conn)
            assert result.ok, (name, result.error)
            body = json.dumps(result.envelope(), default=str)
            assert not (FORECAST_KEYS | {"rating", "gap"}) & _keys(result.data), name
            assert not _WORDS.search(body), (name, _WORDS.search(body))
