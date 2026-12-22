"""Resending a client_msg_id after a failed turn, against real Postgres rows and caps."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import USER_ID
from psycopg.rows import dict_row

from fplcore.db import chat_repo

pytestmark = pytest.mark.db

DAILY_CAP = 3
GLOBAL_CAP = 1.0


@pytest.fixture(scope="module")
def world_url() -> str:
    return load_world()


@pytest.fixture
def conn(world_url: str) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    with psycopg.connect(world_url, row_factory=dict_row) as live:
        live.execute("set search_path to fpl, public")
        live.execute("delete from chat_threads")
        live.execute("delete from chat_usage")
        live.execute("delete from chat_usage_global")
        live.commit()
        yield live


@pytest.fixture
def thread_id(conn: psycopg.Connection[dict[str, Any]]) -> str:
    thread = chat_repo.create_thread(conn, USER_ID)
    conn.commit()
    return str(thread["id"])


def _claim(conn: Any, thread_id: str, msg_id: str = "m1", *, daily_cap: int = DAILY_CAP) -> dict[str, Any]:
    claim = chat_repo.claim_turn(
        conn,
        user_id=USER_ID,
        thread_id=thread_id,
        text="Who should I captain?",
        client_msg_id=msg_id,
        client="test",
        prompt_version="v1",
        rules_version="v1",
        data_version=1,
        daily_cap=daily_cap,
        global_cap_usd=GLOBAL_CAP,
    )
    conn.commit()
    return claim


def _fail(conn: Any, claim: dict[str, Any], *, cost_usd: float = 0.0) -> None:
    chat_repo.fail_turn(
        conn, int(claim["turn_id"]), user_id=USER_ID, error_code="UNAVAILABLE", cost_usd=cost_usd
    )
    conn.commit()


def _abandon(conn: Any, claim: dict[str, Any], *, cost_usd: float = 0.0) -> None:
    assert chat_repo.abandon_turn(conn, int(claim["turn_id"]), user_id=USER_ID, cost_usd=cost_usd)
    conn.commit()


def _turns_used(conn: Any) -> int:
    return int(chat_repo.usage_today(conn, USER_ID)["turns"])


@pytest.mark.parametrize("end", [_fail, _abandon])
def test_one_retry_after_a_failure_is_free(conn: Any, thread_id: str, end: Any) -> None:
    first = _claim(conn, thread_id)
    end(conn, first)
    retry = _claim(conn, thread_id)
    assert retry["status"] == "start"
    assert retry["charged"] is False
    assert retry["user_message_id"] == first["user_message_id"]
    assert retry["turns_left"] == first["turns_left"] == DAILY_CAP - 1
    assert _turns_used(conn) == 1


def test_free_retry_still_works_on_the_last_question_of_the_day(conn: Any, thread_id: str) -> None:
    _fail(conn, _claim(conn, thread_id, daily_cap=1))
    assert _claim(conn, thread_id, daily_cap=1)["status"] == "start"
    assert _turns_used(conn) == 1


def test_repeated_retries_spend_questions_until_the_daily_cap(conn: Any, thread_id: str) -> None:
    charged = []
    for _ in range(4):
        claim = _claim(conn, thread_id)
        assert claim["status"] == "start"
        charged.append(claim["charged"])
        _abandon(conn, claim)
    assert charged == [True, False, True, True]
    assert _turns_used(conn) == DAILY_CAP

    refused = _claim(conn, thread_id)
    assert refused == {"status": "capped", "scope": "user", "turns_left": 0}
    assert _turns_used(conn) == DAILY_CAP


def test_a_question_asked_in_between_does_not_use_up_the_free_retry(conn: Any, thread_id: str) -> None:
    _fail(conn, _claim(conn, thread_id, "m1"))
    _fail(conn, _claim(conn, thread_id, "m2"))
    assert _claim(conn, thread_id, "m1")["charged"] is False


def test_free_retry_is_refused_once_the_global_cap_is_reached(conn: Any, thread_id: str) -> None:
    _abandon(conn, _claim(conn, thread_id), cost_usd=GLOBAL_CAP)
    refused = _claim(conn, thread_id)
    assert refused == {"status": "capped", "scope": "global", "turns_left": 0}
    turns = conn.execute("select count(*) as n from chat_turns").fetchone()
    assert turns["n"] == 1


def test_resending_a_blocked_message_id_costs_a_question(conn: Any, thread_id: str) -> None:
    chat_repo.record_blocked(
        conn,
        user_id=USER_ID,
        thread_id=thread_id,
        text="blocked",
        client_msg_id="m1",
        client="test",
        prompt_version="v1",
        error_code="TOO_LONG",
    )
    conn.commit()
    assert _turns_used(conn) == 0
    claim = _claim(conn, thread_id)
    assert claim["status"] == "start"
    assert claim["charged"] is True
    assert _turns_used(conn) == 1


def test_a_finished_turn_is_replayed_even_at_the_caps(conn: Any, thread_id: str) -> None:
    claim = _claim(conn, thread_id, daily_cap=1)
    chat_repo.complete_turn(
        conn,
        turn_id=int(claim["turn_id"]),
        thread_id=thread_id,
        user_id=USER_ID,
        text="Haaland.",
        citations=[],
        status="ok",
        model="scripted",
        rounds=1,
        tool_call_count=0,
        input_tokens=10,
        output_tokens=5,
        cached_tokens=0,
        cost_usd=GLOBAL_CAP,
        latency_ms=1,
        first_token_ms=1,
        grounding_flags=None,
        repaired=False,
        error_code=None,
    )
    conn.commit()
    replay = _claim(conn, thread_id, daily_cap=1)
    assert replay["status"] == "replay"
    assert replay["text"] == "Haaland."
    assert _turns_used(conn) == 1
