"""However slow or broken the saving is, a finished answer and all its rounds are stored, in order."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import USER_ID
from psycopg.rows import dict_row

from api.chat import runtime as runtime_mod
from api.chat.history import rows_for_round
from api.chat.runtime import ChatRuntime, Prepared, RoundSaver
from fplcore.chat.loop import LoopFinished
from fplcore.chat.types import ChatCfg, Message, ToolCall, Usage
from fplcore.db import chat_repo
from fplcore.limits import account_limits
from fplcore.settings import Settings

pytestmark = pytest.mark.db


@contextmanager
def _open(url: str) -> Iterator[Any]:
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        conn.commit()
        yield conn


@pytest.fixture(scope="module")
def url() -> str:
    return load_world()


@pytest.fixture
def conn(url: str) -> Iterator[Any]:
    with _open(url) as live:
        for table in ("chat_threads", "chat_usage", "chat_usage_global"):
            live.execute(f"delete from {table}")
        live.commit()
        yield live


def _claim(conn: Any, thread_id: str | None = None) -> dict[str, Any]:
    thread_id = thread_id or str(chat_repo.create_thread(conn, USER_ID)["id"])
    claim = chat_repo.claim_turn(
        conn,
        user_id=USER_ID,
        thread_id=thread_id,
        text="Who should I captain?",
        client_msg_id=None,
        client="test",
        prompt_version="v1",
        rules_version="v1",
        data_version=1,
        daily_cap=50,
        global_cap_usd=None,
    )
    conn.commit()
    assert claim["status"] == "start"
    return {**claim, "thread_id": thread_id}


def _round(name: str) -> tuple[Message, list[Message]]:
    call = ToolCall(id="call_0", name="get_player", arguments={"name": name}, raw_arguments=f'{{"name": "{name}"}}')
    return (
        Message(role="assistant", content="", tool_calls=[call]),
        [Message(role="tool", content=name, tool_call_id="call_0")],
    )


def _runtime(url: str) -> ChatRuntime:
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._closing = set()
    runtime.settings = Settings(_env_file=None)
    runtime.cfg = ChatCfg(model="test")
    runtime.open_conn = lambda: _open(url)
    return runtime


def _prepared(claim: dict[str, Any], save: Any) -> Prepared:
    prepared = Prepared(
        kind="start", thread_id=claim["thread_id"], user_id=USER_ID, turn_id=claim["turn_id"],
        user_message_id=1, turns_left=None, limits=account_limits(Settings(_env_file=None), super_user=False, paid=False),
    )
    prepared.saver = RoundSaver(save)
    return prepared


async def _complete(runtime: ChatRuntime, prepared: Prepared) -> None:
    outcome = LoopFinished(
        text="Captain Haaland.", citations=[], data_as_of=None, tools_used=[], grounding="ok", disclaimers=[],
        usage=Usage(), rounds=2, tool_call_count=1, flags=[], repaired=False, error_code=None,
    )
    await runtime._settle(runtime._complete, prepared, outcome, Usage(), Usage(), time.perf_counter(), None)


def _stored(conn: Any, thread_id: str) -> list[str]:
    rows = chat_repo.model_messages(conn, thread_id)
    conn.commit()
    return [row["content"] for row in rows if row["content"]][1:]


async def test_a_round_that_would_not_save_goes_in_with_the_answer(conn: Any, url: str) -> None:
    claim = _claim(conn)

    async def save(*_: Any) -> None:
        raise RuntimeError("database away")

    prepared = _prepared(claim, save)
    assert prepared.saver is not None
    prepared.saver.add(*_round("Haaland"))
    prepared.saver.add(*_round("Salah"))
    await _complete(_runtime(url), prepared)
    assert _stored(conn, claim["thread_id"]) == ["Haaland", "Salah", "Captain Haaland."]


@pytest.mark.parametrize("already_writing", [True, False])
async def test_a_save_still_running_at_the_close_neither_clashes_nor_repeats(
    conn: Any, url: str, monkeypatch: pytest.MonkeyPatch, already_writing: bool
) -> None:
    """The slow save commits just before the answer when it has begun writing, and long after when it has not."""
    monkeypatch.setattr(runtime_mod, "SAVE_WAIT_SECONDS", 0.2)
    claim = _claim(conn)
    begun, let_go, saved = threading.Event(), threading.Event(), threading.Event()

    def write(assistant: Message, results: list[Message]) -> None:
        with _open(url) as mine:
            if already_writing:
                chat_repo.save_round(mine, claim["thread_id"], claim["turn_id"], rows_for_round(assistant, results))
            begun.set()
            let_go.wait(10)
            if not already_writing:
                chat_repo.save_round(mine, claim["thread_id"], claim["turn_id"], rows_for_round(assistant, results))
            mine.commit()
        saved.set()

    async def save(assistant: Message, results: list[Message]) -> None:
        await asyncio.to_thread(write, assistant, results)

    prepared = _prepared(claim, save)
    assert prepared.saver is not None
    prepared.saver.add(*_round("Haaland"))
    await asyncio.to_thread(begun.wait, 5)
    closing = asyncio.create_task(_complete(_runtime(url), prepared))
    if already_writing:
        await asyncio.sleep(0.6)
        assert not closing.done()
        let_go.set()
    await asyncio.wait_for(closing, 5)
    let_go.set()
    assert await asyncio.to_thread(saved.wait, 5)
    assert _stored(conn, claim["thread_id"]) == ["Haaland", "Captain Haaland."]


def test_a_late_round_of_a_stopped_turn_stays_out_of_the_next_question(conn: Any) -> None:
    claim = _claim(conn)
    chat_repo.abandon_turn(conn, claim["turn_id"], user_id=USER_ID, input_tokens=0, output_tokens=0, cached_tokens=0, cost_usd=0)
    conn.commit()
    _claim(conn, claim["thread_id"])
    assert not chat_repo.save_round(conn, claim["thread_id"], claim["turn_id"], rows_for_round(*_round("Haaland")))
    assert _stored(conn, claim["thread_id"]) == ["Who should I captain?"]


def test_rounds_that_reuse_a_call_id_are_kept_but_a_repeat_is_not(conn: Any) -> None:
    claim = _claim(conn)
    for name in ("Haaland", "Salah", "Salah"):
        chat_repo.save_round(conn, claim["thread_id"], claim["turn_id"], rows_for_round(*_round(name)))
    assert _stored(conn, claim["thread_id"]) == ["Haaland", "Salah"]
