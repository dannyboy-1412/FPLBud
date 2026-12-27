"""Searching earlier chats, and the charts under an answer."""

import json
import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import CAPTAIN_ID, ENTRY_ID, FROZEN_NOW, SEASON, USER_ID
from psycopg.rows import dict_row

from api.chat.history import charts_from
from api.chat.tools.chart import ChartArgs, show_chart
from api.chat.tools.past_chats import PastChatArgs, search_past_chats
from fplcore.chat.events import Chart, ChartSeries
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.db import chat_repo
from fplcore.db.stats_repo import next_gw_id, round_values

OTHER_USER = "00000000-0000-4000-8000-0000000000aa"


@pytest.fixture(scope="module")
def world() -> str:
    return load_world()


@pytest.fixture
def conn(world: str) -> Iterator[Any]:
    """Everything a test writes is rolled back."""
    del world
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as opened:
        opened.execute("set search_path to fpl, public")
        yield opened
        opened.rollback()


def _ctx(user: str = USER_ID, *, thread: str = "", draws: bool = True) -> ToolContext:
    return ToolContext(
        user_id=user,
        entry_id=ENTRY_ID,
        season_id=SEASON,
        weights={},
        snapshot_id=None,
        data_version=1,
        now=FROZEN_NOW,
        has_team=True,
        thread_id=thread,
        draws_charts=draws,
    )


def _user(conn: Any, user: str) -> None:
    conn.execute("insert into auth.users (id, email) values (%s, %s) on conflict do nothing", [user, f"{user}@x.test"])


def _chat(conn: Any, user: str, title: str, question: str, answer: str, tools: list[Any] | None = None) -> tuple[str, int]:
    thread = conn.execute(
        "insert into chat_threads (user_id, title) values (%s, %s) returning id", [user, title]
    ).fetchone()["id"]
    turn = conn.execute(
        """
        insert into chat_turns (thread_id, user_id, prompt_version, status)
        values (%s, %s, 'test', 'ok') returning id
        """,
        [thread, user],
    ).fetchone()["id"]
    rows: list[tuple[str, str, Any, str | None]] = [("user", question, None, None)]
    for index, body in enumerate(tools or []):
        call = json.dumps([{"id": f"c{index}", "name": "show_chart", "arguments": {}}])
        rows += [("assistant", "", call, None), ("tool", body, None, f"c{index}")]
    rows.append(("assistant", answer, None, None))
    for seq, (role, content, calls, call_id) in enumerate(rows, start=1):
        conn.execute(
            """
            insert into chat_messages (thread_id, turn_id, seq, role, content, tool_calls, tool_call_id)
            values (%s, %s, %s, %s, %s, %s::jsonb, %s)
            """,
            [thread, turn, seq, role, content, calls, call_id],
        )
    return str(thread), int(turn)


def _search(conn: Any, ctx: ToolContext, query: str | None = None, days: int | None = None) -> list[dict[str, Any]]:
    result = search_past_chats.handler(ctx, PastChatArgs(query=query, days=days), conn)
    assert result.ok and result.data is not None
    return result.data["past_chats"]


@pytest.mark.db
def test_only_this_users_other_chats_are_searched(conn: Any) -> None:
    _user(conn, OTHER_USER)
    here, _ = _chat(conn, USER_ID, "Now", "Should I sell Isak now?", "Hold Isak.")
    _chat(conn, USER_ID, "Isak plan", "Is Isak worth it?", "Buy [[p:5|Isak]] and **captain** him.")
    _chat(conn, USER_ID, "Keepers", "Best keeper?", "Raya.")
    _chat(conn, OTHER_USER, "Isak secret", "Is Isak worth it?", "Private.")
    found = _search(conn, _ctx(thread=here), "Isak transfers")
    assert [row["chat"] for row in found] == ["Isak plan"]
    assert found[0]["answer"] == "Buy Isak and captain him."
    assert {row["chat"] for row in _search(conn, _ctx(thread=here))} == {"Isak plan", "Keepers"}


@pytest.mark.db
def test_archived_and_old_chats_stay_out_and_a_search_is_never_query_syntax(conn: Any) -> None:
    gone, _ = _chat(conn, USER_ID, "Gone", "Is Isak fit?", "Yes.")
    old, _ = _chat(conn, USER_ID, "Old", "Is Isak fit?", "He was.")
    conn.execute("update chat_threads set archived_at = now() where id = %s", [gone])
    conn.execute("update chat_messages set created_at = now() - interval '40 days' where thread_id = %s", [old])
    assert [row["chat"] for row in _search(conn, _ctx(), "Isak")] == ["Old"]
    assert _search(conn, _ctx(), "Isak", days=7) == []
    for query in ("!!! & | (", "'; drop table x; --", "Isak:* & !fit", "the"):
        _search(conn, _ctx(), query)


def _draw(conn: Any, ctx: ToolContext | None = None, **args: Any) -> ToolResult:
    return show_chart.handler(ctx or _ctx(), ChartArgs(**args), conn)


@pytest.mark.db
def test_a_line_chart_leaves_a_gap_where_there_was_no_match(conn: Any) -> None:
    conn.execute("delete from player_match_points where player_id = %s", [CAPTAIN_ID])
    for fixture, gameweek, points in ((9001, 5, 2), (9002, 7, 6), (9003, 7, 3)):
        conn.execute(
            """
            insert into player_match_points
              (season_id, player_id, fixture_id, round, total_points, minutes,
               opponent_team, was_home, starts, goals_scored, assists, clean_sheets, bonus)
            values (%s, %s, %s, %s, %s, 90, 2, true, 1, 0, 0, 0, 0)
            """,
            [SEASON, CAPTAIN_ID, fixture, gameweek, points],
        )
    result = _draw(conn, kind="points", player_ids=[CAPTAIN_ID])
    assert result.ok and result.data is not None, result.error
    chart = result.data["chart"]
    assert chart["labels"] == ["GW 5", "GW 6", "GW 7"]
    # A double gameweek is added up, and a blank is a gap, not a zero.
    assert chart["series"][0]["values"] == [2.0, None, 9.0]
    assert result.data["players"][0]["total"] == 11
    assert result.data["players"][0]["gws_with_6_or_more"] == 1
    # FPL lists a match before it is played, with zeros. That is not a blank.
    conn.execute("update gameweeks set finished = false where id = 7")
    conn.execute("update player_match_points set round = 6 where fixture_id = 9001")
    early = _draw(conn, kind="points", player_ids=[CAPTAIN_ID])
    assert early.error is not None and early.error.code == "NO_DATA"
    conn.execute("update gameweeks set finished = true where id = 7")
    # A player who has not played is named in words, not drawn as an empty line.
    conn.execute("delete from player_match_points where player_id = 12")
    conn.execute("update players set minutes = 0, history_minutes = null where id = 12")
    both = _draw(conn, kind="points", player_ids=[CAPTAIN_ID, 12])
    assert both.data is not None and len(both.data["chart"]["series"]) == 1
    assert any("no matches on record" in note for note in both.notes)


@pytest.mark.db
def test_matches_an_injured_player_missed_are_zeros_not_gaps(conn: Any) -> None:
    team = conn.execute("select team_id from players where id = %s", [CAPTAIN_ID]).fetchone()["team_id"]
    conn.execute("delete from player_match_points where player_id = %s and round > 5", [CAPTAIN_ID])
    conn.execute("delete from fixtures where event in (6, 7, 8) and %s in (team_h, team_a)", [team])
    for gameweek in (6, 8):  # The club has no match in GW7.
        conn.execute(
            """
            insert into fixtures
              (season_id, id, event, team_h, team_a, team_h_difficulty, team_a_difficulty, finished)
            values (%s, %s, %s, %s, %s, 3, 3, true)
            """,
            [SEASON, 9100 + gameweek, gameweek, team, 1 if team != 1 else 2],
        )
    conn.execute(
        """
        insert into player_match_points
          (season_id, player_id, fixture_id, round, total_points, minutes,
           opponent_team, was_home, starts, goals_scored, assists, clean_sheets, bonus)
        values (%s, %s, 9105, 5, 4, 90, 2, true, 1, 0, 0, 0, 0)
        on conflict do nothing
        """,
        [SEASON, CAPTAIN_ID],
    )
    conn.execute("update players set history_minutes = minutes where id = %s", [CAPTAIN_ID])
    values = round_values(conn, SEASON, [CAPTAIN_ID], "points")[CAPTAIN_ID]
    assert (values.get(6), values.get(7), values.get(8)) == (0.0, None, 0.0)
    # When his minutes have moved on, the sync is behind and nothing is assumed.
    conn.execute("update players set history_minutes = minutes - 90 where id = %s", [CAPTAIN_ID])
    assert max(round_values(conn, SEASON, [CAPTAIN_ID], "points")[CAPTAIN_ID]) == 5


@pytest.mark.db
def test_a_fixture_chart_takes_clubs_and_the_clubs_of_players(conn: Any) -> None:
    result = _draw(conn, kind="fixtures", player_ids=[CAPTAIN_ID], teams=["Newcastle"], gameweeks=3)
    assert result.ok and result.data is not None, result.error
    chart = result.data["chart"]
    start = next_gw_id(conn, SEASON)
    assert chart["labels"] == [f"GW {gw}" for gw in range(start, start + 3)]
    assert len(chart["rows"]) == 2
    assert all(len(row["cells"]) == 3 for row in chart["rows"])


@pytest.mark.db
def test_a_chart_needs_a_client_that_can_draw_and_something_to_draw(conn: Any) -> None:
    terminal = _draw(conn, _ctx(draws=False), kind="points", player_ids=[CAPTAIN_ID])
    assert terminal.error is not None and "in words" in (terminal.error.hint or "")
    for args in ({"kind": "xg"}, {"kind": "fixtures"}, {"kind": "points", "player_ids": [1, 2, 3, 4, 5]}):
        result = _draw(conn, **args)
        assert result.error is not None and result.error.code == "INVALID_ARGUMENT", args


@pytest.mark.db
def test_saved_charts_are_found_again_by_turn(conn: Any) -> None:
    chart = Chart(kind="line", title="T", unit="points", labels=["GW 1"], series=[ChartSeries(name="A", values=[1])])
    body = json.dumps({"ok": True, "data": {"chart": chart.model_dump(mode="json")}})
    failed = json.dumps({"ok": False, "error": {"code": "NO_DATA", "message": "x"}})
    thread, turn = _chat(conn, USER_ID, "C", "Chart?", "Here.", [body, failed])
    rows = chat_repo.chart_results(conn, thread)
    assert {row["turn_id"] for row in rows} == {turn} and len(rows) == 2
    assert charts_from(str(row["content"]) for row in rows) == [chart]
    assert chat_repo.chart_results(conn, thread, turn_id=turn + 1) == []
    assert [row["turn_id"] for row in chat_repo.visible_messages(conn, thread)] == [turn, turn]


def test_a_broken_or_repeated_saved_chart_is_skipped() -> None:
    chart = Chart(kind="line", title="T", unit="points", labels=["GW 1"], series=[ChartSeries(name="A", values=[1])])
    good = json.dumps({"data": {"chart": chart.model_dump(mode="json")}})
    assert charts_from([good, good, "not json", "[]", "null", '{"data": {"chart": {"kind": "pie"}}}']) == [chart]
