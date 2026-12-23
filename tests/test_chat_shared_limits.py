"""Limits that must hold when many people ask at once, on one API server or several."""

import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import USER_ID
from psycopg.rows import dict_row

from api.chat import runtime as runtime_mod
from api.chat.runtime import ChatRuntime, Prepared, Refuse
from fplcore.chat.guard import IdentityFinaliser
from fplcore.chat.registry import ToolRegistry, null_connection
from fplcore.chat.testing import text_turn
from fplcore.db import chat_repo
from fplcore.settings import Settings

pytestmark = pytest.mark.db

OTHERS = [f"00000000-0000-0000-0000-0000000000{n:02d}" for n in range(10, 30)]


@pytest.fixture(scope="module")
def world_url() -> str:
    url = load_world()
    with _open(url) as conn:
        for user in OTHERS:
            conn.execute("insert into auth.users (id, email) values (%s, %s) on conflict do nothing", [user, f"{user}@x"])
    return url


@contextmanager
def _open(url: str) -> Iterator[Any]:
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        conn.commit()
        yield conn


@pytest.fixture
def conn(world_url: str) -> Iterator[Any]:
    with _open(world_url) as live:
        for table in ("chat_threads", "chat_usage", "chat_usage_global"):
            live.execute(f"delete from {table}")
        live.commit()
        yield live


def _claim(conn: Any, user: str = USER_ID, *, thread: str | None = None, **limits: Any) -> dict[str, Any]:
    thread_id = thread or str(chat_repo.create_thread(conn, user)["id"])
    options: dict[str, Any] = {"daily_cap": 50, "global_cap_usd": None, "slots": 2, "queue_length": 5, **limits}
    conn.commit()
    chat_repo.sweep_dead_turns(conn)
    conn.commit()
    claim = chat_repo.claim_turn(
        conn,
        user_id=user,
        thread_id=thread_id,
        text="Who should I captain?",
        client_msg_id=None,
        client="test",
        prompt_version="v1",
        rules_version="v1",
        data_version=1,
        **options,
    )
    conn.commit()
    return {**claim, "thread_id": thread_id}


def _finish(conn: Any, claim: dict[str, Any], user: str = USER_ID, *, cost: float = 0.0, shared: bool = True) -> None:
    chat_repo.fail_turn(
        conn, claim["turn_id"], user_id=user, error_code="X", cost_usd=cost, shared_budget=shared
    )
    conn.commit()


def _take(conn: Any, claim: dict[str, Any], slots: int = 2) -> int | None:
    place = chat_repo.take_slot(conn, claim["turn_id"], slots=slots)
    conn.commit()
    return place


def _status(conn: Any, claim: dict[str, Any]) -> str:
    return str(conn.execute("select status from chat_turns where id = %s", [claim["turn_id"]]).fetchone()["status"])


def test_one_account_cannot_run_answers_in_every_tab(conn: Any) -> None:
    first = _claim(conn, running_cap=1)
    assert first["status"] == "start"
    assert _claim(conn, running_cap=1)["status"] == "user_busy"
    assert _claim(conn, thread=first["thread_id"], running_cap=1)["status"] == "busy"
    assert _claim(conn, OTHERS[0], running_cap=1)["status"] == "start"
    _finish(conn, first)
    assert _claim(conn, running_cap=1)["status"] == "start"


def test_two_tabs_sending_at_the_same_moment_get_one_answer(conn: Any, world_url: str) -> None:
    found: list[str] = []
    gate = threading.Barrier(6)

    def ask() -> None:
        with _open(world_url) as mine:
            gate.wait()
            found.append(_claim(mine, running_cap=1)["status"])

    threads = [threading.Thread(target=ask) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(found) == ["start"] + ["user_busy"] * 5


def test_an_account_stops_at_its_own_daily_cost(conn: Any) -> None:
    _finish(conn, _claim(conn), cost=0.31)
    assert _claim(conn, daily_cost_usd=0.30) | {"thread_id": ""} == {
        "status": "capped", "scope": "cost", "turns_left": 0, "thread_id": "",
    }
    assert _claim(conn, OTHERS[0], daily_cost_usd=0.30)["status"] == "start"


def test_a_super_user_does_not_use_the_shared_budget(conn: Any) -> None:
    _finish(conn, _claim(conn), cost=5.0, shared=False)
    assert chat_repo.global_spend(conn) == 0
    assert chat_repo.usage_today(conn, USER_ID)["cost_usd"] == 5.0
    _finish(conn, _claim(conn), cost=1.0)
    assert chat_repo.global_spend(conn) == 1.0


def test_the_minute_limit_counts_every_chat(conn: Any) -> None:
    for _ in range(2):
        _finish(conn, _claim(conn, minute_cap=2))
    assert _claim(conn, minute_cap=2)["status"] == "too_fast"
    conn.execute("update chat_turns set started_at = now() - interval '61 seconds'")
    assert _claim(conn, minute_cap=2)["status"] == "start"


def test_the_line_is_first_come_first_served(conn: Any) -> None:
    turns = [_claim(conn, user) for user in OTHERS[:5]]
    assert [turn["active"] for turn in turns] == [True, True, False, False, False]
    assert [_take(conn, turn) for turn in turns] == [0, 0, 1, 2, 3]
    _finish(conn, turns[0], OTHERS[0])
    # The last in line looks first and still has to wait: the free slot belongs to the one ahead.
    assert _take(conn, turns[4]) == 2
    assert _take(conn, turns[2]) == 0
    assert _take(conn, turns[4]) == 2


def test_a_full_line_refuses_without_charging(conn: Any) -> None:
    for user in OTHERS[:3]:
        assert _claim(conn, user, slots=1, queue_length=2)["status"] == "start"
    assert _claim(conn, slots=1, queue_length=2)["status"] == "full"
    assert chat_repo.usage_today(conn, USER_ID)["turns"] == 0
    assert conn.execute("select count(*) as n from chat_slots").fetchone()["n"] == 3


def test_many_servers_never_run_more_than_the_limit(conn: Any, world_url: str) -> None:
    gate = threading.Barrier(12)
    active: list[bool] = []

    def ask(user: str) -> None:
        with _open(world_url) as mine:
            gate.wait()
            active.append(_claim(mine, user, slots=4, queue_length=20)["active"])

    threads = [threading.Thread(target=ask, args=[user]) for user in OTHERS[:12]]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert len(active) == 12 and sum(active) == 4


def test_a_dead_server_gives_its_slots_and_users_back(conn: Any) -> None:
    lost = _claim(conn, slots=1, running_cap=1)
    waiting = _claim(conn, OTHERS[0], slots=1)
    assert waiting["active"] is False
    conn.execute("update chat_slots set expires_at = now() - interval '1 second' where turn_id = %s", [lost["turn_id"]])
    conn.commit()
    assert _take(conn, waiting, slots=1) == 0
    assert _claim(conn, slots=1, running_cap=1)["status"] == "start"
    assert _status(conn, lost) == "abandoned"


def test_a_question_in_line_on_a_dead_server_is_given_back(conn: Any) -> None:
    _claim(conn, OTHERS[0], slots=1)
    lost = _claim(conn, slots=1)
    assert lost["active"] is False and chat_repo.usage_today(conn, USER_ID)["turns"] == 1
    conn.execute("update chat_slots set expires_at = now() - interval '1 second' where turn_id = %s", [lost["turn_id"]])
    for _ in range(2):
        chat_repo.sweep_dead_turns(conn)
        conn.commit()
    assert _status(conn, lost) == "capped" and chat_repo.usage_today(conn, USER_ID)["turns"] == 0


def test_the_sweep_does_not_wait_for_a_turn_that_is_finishing(conn: Any, world_url: str) -> None:
    lost = _claim(conn)
    conn.execute("update chat_slots set expires_at = now() - interval '1 second'")
    conn.commit()
    with _open(world_url) as other:
        other.execute("select 1 from chat_slots where turn_id = %s for update", [lost["turn_id"]])
        conn.execute("set local lock_timeout = '500ms'")
        chat_repo.sweep_dead_turns(conn)
        conn.commit()
        other.rollback()
    assert _status(conn, lost) == "running"


def test_someone_who_left_the_line_does_not_block_it(conn: Any) -> None:
    running = _claim(conn, OTHERS[0], slots=1)
    gone = _claim(conn, OTHERS[1], slots=1)
    waiting = _claim(conn, OTHERS[2], slots=1)
    conn.execute("update chat_slots set expires_at = now() - interval '1 second' where turn_id = %s", [gone["turn_id"]])
    conn.commit()
    _finish(conn, running, OTHERS[0])
    assert _take(conn, waiting, slots=1) == 0
    assert _take(conn, gone, slots=1) == 1 or _status(conn, gone) != "running"


def test_a_refund_gives_the_question_back_once(conn: Any) -> None:
    claim = _claim(conn, slots=1)
    assert chat_repo.usage_today(conn, USER_ID)["turns"] == 1
    for _ in range(2):
        chat_repo.refund_turn(conn, claim["turn_id"], user_id=USER_ID, charged=True, error_code="BUSY")
        conn.commit()
    assert chat_repo.usage_today(conn, USER_ID)["turns"] == 0
    assert _status(conn, claim) == "capped"
    assert conn.execute("select count(*) as n from chat_slots").fetchone()["n"] == 0


# ---------- the runtime, on real rows ----------


class SlowLlm:
    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.running = 0
        self.most = 0

    async def stream(self, *_args: Any, **_kwargs: Any) -> Any:
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await self.release.wait()
            return text_turn("Roll the transfer.")
        finally:
            self.running -= 1


def _runtime(url: str, monkeypatch: pytest.MonkeyPatch, llm: Any, **settings: Any) -> ChatRuntime:
    async def no_refresh(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def no_title(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runtime_mod, "refresh_published_squad", no_refresh)
    monkeypatch.setattr(runtime_mod, "write_thread_title", no_title)
    monkeypatch.setattr(runtime_mod, "QUEUE_POLL_SECONDS", 0.05)

    @contextmanager
    def opener() -> Iterator[Any]:
        with _open(url) as conn:
            yield conn
            conn.commit()

    return ChatRuntime(
        settings=Settings(**{"chat_max_concurrent_turns": 1, "chat_queue_seconds": 5, **settings}),
        open_conn=opener,
        llm=llm,
        tools=ToolRegistry([], open_conn=null_connection),
        finaliser=IdentityFinaliser(),
    )


async def _ask(runtime: ChatRuntime, conn: Any, user: str) -> Prepared | Refuse:
    thread = chat_repo.create_thread(conn, user)
    conn.commit()
    return await runtime.prepare(
        user_id=user, thread_id=str(thread["id"]), text="Who should I captain?", client_msg_id=None, client="test"
    )


async def _collect(runtime: ChatRuntime, prepared: Any, into: list[Any]) -> None:
    async for event in runtime.events(prepared):
        into.append(event)


@pytest.mark.asyncio
async def test_a_queued_question_sees_its_place_then_gets_an_answer(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    # Two runtimes stand in for two API servers.
    servers = [_runtime(world_url, monkeypatch, llm), _runtime(world_url, monkeypatch, llm)]
    logs: list[list[Any]] = [[], [], []]
    tasks = []
    for index, user in enumerate(OTHERS[:3]):
        runtime = servers[index % 2]
        prepared = await _ask(runtime, conn, user)
        assert isinstance(prepared, Prepared)
        tasks.append(asyncio.create_task(_collect(runtime, prepared, logs[index])))
    await asyncio.sleep(0.5)
    assert llm.running == 1
    llm.release.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert llm.most == 1
    queued = [[e.position for e in log if getattr(e, "phase", "") == "queued"] for log in logs]
    assert queued[0] == [] and queued[1] == [1] and queued[2][0] == 2
    assert all(type(log[0]).__name__ == "TurnStart" and log[-1].status == "ok" for log in logs)
    assert conn.execute("select count(*) as n from chat_slots").fetchone()["n"] == 0


@pytest.mark.asyncio
async def test_a_wait_that_runs_out_is_not_charged(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm, chat_queue_seconds=0.3)
    first = await _ask(runtime, conn, OTHERS[0])
    second = await _ask(runtime, conn, OTHERS[1])
    running = asyncio.create_task(_collect(runtime, first, []))
    log: list[Any] = []
    await _collect(runtime, second, log)
    error = next(event for event in log if type(event).__name__ == "ErrorEvent")
    assert (error.code, error.retryable, error.turns_left_today) == ("BUSY", True, 10)
    assert chat_repo.usage_today(conn, OTHERS[1])["turns"] == 0
    conn.commit()
    llm.release.set()
    await running


@pytest.mark.asyncio
async def test_leaving_the_line_is_not_charged_and_frees_the_place(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm)
    first = await _ask(runtime, conn, OTHERS[0])
    second = await _ask(runtime, conn, OTHERS[1])
    running = asyncio.create_task(_collect(runtime, first, []))
    leaving = asyncio.create_task(_collect(runtime, second, []))
    await asyncio.sleep(0.3)
    leaving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leaving
    assert chat_repo.usage_today(conn, OTHERS[1])["turns"] == 0
    assert conn.execute("select count(*) as n from chat_slots").fetchone()["n"] == 1
    conn.commit()
    llm.release.set()
    await running


@pytest.mark.asyncio
async def test_a_failure_while_reading_the_squad_does_not_lock_the_user_out(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    llm.release.set()
    runtime = _runtime(world_url, monkeypatch, llm)
    real = runtime_mod.build_context
    monkeypatch.setattr(runtime_mod, "build_context", lambda *_a, **_k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        await _ask(runtime, conn, OTHERS[0])
    assert chat_repo.usage_today(conn, OTHERS[0])["turns"] == 0
    conn.commit()
    monkeypatch.setattr(runtime_mod, "build_context", real)
    assert isinstance(await _ask(runtime, conn, OTHERS[0]), Prepared)


@pytest.mark.asyncio
async def test_a_cancelled_lookup_does_not_trap_the_next_one() -> None:
    from pydantic import BaseModel

    from fplcore.chat.registry import BoundTool
    from fplcore.chat.types import ToolCall, ToolContext, ToolResult, TurnCounters

    class Nothing(BaseModel):
        pass

    gate = threading.Event()

    def slow(_ctx: Any, _args: Any, _conn: Any) -> ToolResult:
        gate.wait(5)
        return ToolResult(ok=True, data={})

    registry = ToolRegistry([BoundTool("slow", "d", Nothing, slow, timeout_s=5)], open_conn=null_connection, db_slots=1)
    ctx = ToolContext(
        user_id="u", entry_id=None, season_id=None, weights={}, snapshot_id=None, data_version=None, now=None,  # type: ignore[arg-type]
    )
    seen: dict[str, ToolResult] = {}
    call = ToolCall(id="1", name="slow", arguments={})
    first = asyncio.create_task(registry.execute(call, ctx, seen, TurnCounters()))
    await asyncio.sleep(0.05)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    again = asyncio.create_task(registry.execute(call, ctx, seen, TurnCounters()))
    await asyncio.sleep(0.05)
    # The thread is still busy, so its slot is not free yet.
    assert not again.done() and registry._db_slots.locked()
    gate.set()
    assert (await asyncio.wait_for(again, 5)).ok


@pytest.mark.asyncio
async def test_a_slow_database_does_not_lose_your_place(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm)
    first = await _ask(runtime, conn, OTHERS[0])
    second = await _ask(runtime, conn, OTHERS[1])
    running = asyncio.create_task(_collect(runtime, first, []))
    real, looks = chat_repo.take_slot, []

    def flaky(*args: Any, **kwargs: Any) -> int | None:
        looks.append(1)
        if len(looks) < 4:
            raise psycopg.OperationalError("pool is full")
        return real(*args, **kwargs)

    monkeypatch.setattr(chat_repo, "take_slot", flaky)
    log: list[Any] = []
    waiting = asyncio.create_task(_collect(runtime, second, log))
    await asyncio.sleep(0.6)
    llm.release.set()
    await asyncio.wait_for(asyncio.gather(running, waiting), 10)
    assert len(looks) > 3 and log[-1].status == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("left_during", ["answer", "line", "before_the_first_event"])
async def test_a_dropped_connection_frees_the_user_at_once(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch, left_during: str
) -> None:
    """Over a real socket: the server cancels in a way task.cancel() does not imitate."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    import uvicorn
    from fastapi import FastAPI

    from api.routers.chat import ChatStream

    people = OTHERS[1:9]
    queued = left_during == "line"
    runtime = _runtime(
        world_url, monkeypatch, SlowLlm(), chat_max_concurrent_turns=1 if queued else 50, chat_queue_length=50
    )
    if queued:
        _claim(conn, OTHERS[0], slots=1)
    if left_during == "before_the_first_event":
        real = runtime._prepare_sync

        def slow(*args: Any, **kwargs: Any) -> Any:
            prepared = real(*args, **kwargs)
            time.sleep(0.3)
            return prepared

        monkeypatch.setattr(runtime, "_prepare_sync", slow)
    app = FastAPI()

    @app.post("/{user}/{thread}")
    async def send(user: str, thread: str) -> Any:
        return ChatStream(
            runtime,
            await runtime.prepare(  # type: ignore[arg-type]
                user_id=user, thread_id=thread, text="Who should I captain?", client_msg_id=None, client="test"
            ),
        )

    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(8))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="critical"))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    # Threads that are all busy leave the longest gap between asking for a write and it starting.
    busy = [asyncio.create_task(asyncio.to_thread(time.sleep, 0.05)) for _ in range(40)]

    async def leave(user: str) -> None:
        thread = chat_repo.create_thread(conn, user)["id"]
        conn.commit()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"POST /{user}/{thread} HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n".encode())
        await writer.drain()
        if left_during == "before_the_first_event":
            await asyncio.sleep(0.1)
        else:
            await asyncio.wait_for(reader.readuntil(b"queued" if queued else b"thinking"), 10)
        writer.close()

    try:
        await asyncio.gather(*(leave(user) for user in people))
        await asyncio.gather(*busy)
        give_up = time.monotonic() + 5
        while True:
            left = conn.execute(
                "select count(*) as n from chat_turns where status = 'running' and user_id <> %s", [OTHERS[0]]
            ).fetchone()["n"]
            started = conn.execute(
                "select count(*) as n from chat_turns where user_id <> %s", [OTHERS[0]]
            ).fetchone()["n"]
            conn.commit()
            if (left == 0 and started == len(people)) or time.monotonic() > give_up:
                break
            await asyncio.sleep(0.05)
        assert (left, started) == (0, len(people))
        assert conn.execute("select count(*) as n from chat_slots").fetchone()["n"] == int(queued)
        if queued:
            assert all(chat_repo.usage_today(conn, user)["turns"] == 0 for user in people)
        conn.commit()
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, 10)


@pytest.mark.asyncio
async def test_web_searches_do_not_hold_up_quick_tools() -> None:
    from pydantic import BaseModel

    from fplcore.chat import registry as registry_mod
    from fplcore.chat.registry import BoundTool
    from fplcore.chat.types import ToolCall, ToolContext, ToolResult, TurnCounters

    class Args(BaseModel):
        n: int = 0

    gate = threading.Event()

    def search(_ctx: Any, _args: Any, _conn: Any) -> ToolResult:
        gate.wait(5)
        return ToolResult(ok=True, data={})

    def quick(_ctx: Any, _args: Any, _conn: Any) -> ToolResult:
        return ToolResult(ok=True, data={})

    registry = ToolRegistry(
        [
            BoundTool("search", "d", Args, search, timeout_s=9, needs_conn=False, uses_web=True),
            BoundTool("quick", "d", Args, quick, timeout_s=9, needs_conn=False),
        ],
        open_conn=null_connection,
    )
    registry._web_slots = asyncio.Semaphore(2)
    assert registry_mod.WEB_SLOTS >= 10
    ctx = ToolContext(
        user_id="u", entry_id=None, season_id=None, weights={}, snapshot_id=None, data_version=None, now=None,  # type: ignore[arg-type]
    )
    searches = [
        asyncio.create_task(
            registry.execute(ToolCall(id=str(n), name="search", arguments={"n": n}), ctx, {}, TurnCounters())
        )
        for n in range(4)
    ]
    await asyncio.sleep(0.05)
    done = await asyncio.wait_for(
        registry.execute(ToolCall(id="q", name="quick", arguments={}), ctx, {}, TurnCounters()), 1
    )
    assert done.ok and registry._web_slots.locked()
    gate.set()
    assert all(result.ok for result in await asyncio.gather(*searches))


# ---------- answers that carry on without a reader ----------


async def _until(check: Any, seconds: float = 5) -> None:
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it never happened")


async def _read(events: Any, into: list[Any]) -> None:
    async for event in events:
        into.append(event)


@pytest.mark.asyncio
async def test_an_answer_carries_on_when_its_reader_leaves_and_can_be_read_again(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm)
    prepared = await _ask(runtime, conn, USER_ID)
    first: list[Any] = []
    reader = asyncio.create_task(_read(runtime.start(prepared, "m1"), first))
    await _until(lambda: llm.running == 1)
    reader.cancel()
    await asyncio.sleep(0.1)
    assert llm.running == 1
    # Back again, then in a second tab. Someone else gets nothing.
    assert await runtime.follow(prepared.turn_id, OTHERS[0]) is None
    logs: list[list[Any]] = [[], []]
    back = [asyncio.create_task(_read(await runtime.follow(prepared.turn_id, USER_ID), log)) for log in logs]
    await asyncio.sleep(0.05)
    llm.release.set()
    await asyncio.wait_for(asyncio.gather(*back), 10)
    assert logs[0] == logs[1] and type(logs[0][0]).__name__ == "TurnStart" and logs[0][-1].status == "ok"
    # Finished long ago: the saved answer.
    later: list[Any] = []
    await _read(await runtime.follow(prepared.turn_id, USER_ID), later)
    assert [e.text for e in later if type(e).__name__ == "MessageFinal"] == ["Roll the transfer."]
    assert runtime.live.get(prepared.turn_id, USER_ID) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["turn", "message", "thread"])
async def test_stopping_an_answer_frees_the_user_before_it_returns(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm)
    prepared = await _ask(runtime, conn, USER_ID)
    log: list[Any] = []
    reader = asyncio.create_task(_read(runtime.start(prepared, "m1"), log))
    await _until(lambda: llm.running == 1)
    assert not await runtime.stop(OTHERS[0], turn_id=prepared.turn_id)
    assert llm.running == 1
    which = {"turn": {"turn_id": prepared.turn_id}, "message": {"client_msg_id": "m1"}, "thread": {"thread_id": prepared.thread_id}}
    assert await runtime.stop(USER_ID, **which[by])
    assert _status(conn, {"turn_id": prepared.turn_id}) == "abandoned"
    assert conn.execute("select count(*) as n from chat_slots").fetchone()["n"] == 0
    conn.commit()
    await asyncio.wait_for(reader, 5)
    assert log[-2].code == "STOPPED" and log[-1].status == "error"
    assert isinstance(await _ask(runtime, conn, USER_ID), Prepared)


@pytest.mark.asyncio
async def test_stop_pressed_before_the_question_was_saved(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm)
    assert not await runtime.stop(USER_ID, client_msg_id="m1")
    prepared = await _ask(runtime, conn, USER_ID)
    await asyncio.wait_for(_read(runtime.start(prepared, "m1"), []), 5)
    await asyncio.wait_for(runtime.aclose(), 10)
    assert llm.most == 0 and chat_repo.usage_today(conn, USER_ID)["turns"] == 0
    assert _status(conn, {"turn_id": prepared.turn_id}) == "capped"


@pytest.mark.asyncio
async def test_another_server_can_stop_and_follow_an_answer(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_mod, "SLOT_RENEW_SECONDS", 0.1)
    monkeypatch.setattr(runtime_mod, "FOLLOW_POLL_SECONDS", 0.05)
    llm = SlowLlm()
    mine, other = _runtime(world_url, monkeypatch, llm), _runtime(world_url, monkeypatch, llm)
    prepared = await _ask(mine, conn, USER_ID)
    reader = asyncio.create_task(_read(mine.start(prepared, "m1"), []))
    await _until(lambda: llm.running == 1)
    seen: list[Any] = []
    following = asyncio.create_task(_read(await other.follow(prepared.turn_id, USER_ID), seen))
    assert not await other.stop(OTHERS[0], turn_id=prepared.turn_id)
    assert await other.stop(USER_ID, turn_id=prepared.turn_id)
    await asyncio.wait_for(asyncio.gather(reader, following), 5)
    assert _status(conn, {"turn_id": prepared.turn_id}) == "abandoned"
    assert seen[0].phase == "thinking" and seen[-2].message == "This answer was stopped before it finished."


@pytest.mark.asyncio
async def test_a_deploy_lets_an_unwatched_answer_finish(
    conn: Any, world_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = SlowLlm()
    runtime = _runtime(world_url, monkeypatch, llm, app_env="production")
    prepared = await _ask(runtime, conn, USER_ID)
    runtime.start(prepared, "m1")
    await _until(lambda: llm.running == 1)
    closing = asyncio.create_task(runtime.aclose())
    await asyncio.sleep(0.3)
    assert not closing.done()
    llm.release.set()
    await asyncio.wait_for(closing, 10)
    assert _status(conn, {"turn_id": prepared.turn_id}) == "ok"


def test_the_chat_page_is_told_what_became_of_the_last_question(conn: Any, world_url: str, monkeypatch: Any) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.chat.auth_dep import chat_user
    from api.routers import chat as chat_routes

    app = FastAPI()
    app.state.chat_runtime = _runtime(world_url, monkeypatch, SlowLlm())
    app.include_router(chat_routes.router)
    app.dependency_overrides[chat_user] = lambda: {"id": USER_ID}
    claim = _claim(conn)
    path = f"/chat/threads/{claim['thread_id']}"
    with TestClient(app) as client:
        body = client.get(path).json()
        assert (body["running_turn"], body["unanswered"]) == (claim["turn_id"], None)
        chat_repo.abandon_turn(conn, claim["turn_id"], user_id=USER_ID)
        conn.commit()
        body = client.get(path).json()
        assert (body["running_turn"], body["unanswered"]) == (None, "This answer was stopped before it finished.")
        assert client.get("/chat/turns/999999/stream").status_code == 404
        assert client.post("/chat/stop", json={}).status_code == 422
        assert client.delete(path).status_code == 204
