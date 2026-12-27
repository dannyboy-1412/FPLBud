"""Requests, background runs and servers that overlap must not block or overwrite each other."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import jwt
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import ENTRY_ID, FROZEN_NOW, USER_ID
from fastapi import Depends, FastAPI
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from api import auth, deps, services, worker
from api.deps import ShortDb, db_conn, get_settings_dep, short_db
from api.limiter import limiter
from api.routers import health, me, public, stats, suggestions
from fplcore.agent import runner
from fplcore.agent.queue import RunTakenOver, claim_run, enqueue_run, finish_run, update_progress
from fplcore.db import set_search_path
from fplcore.db.repos import save_snapshot
from fplcore.models import PicksPayload
from fplcore.optimise import run_solver
from fplcore.settings import Settings
from fplcore.team_import import TeamSnapshot, snapshot_from_row
from ingest import run as ingest_run

SECRET = "a-test-secret-that-is-long-enough-for-hs256"
OTHER_USER = "00000000-0000-4000-8000-000000000002"


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "supabase_jwt_secret": SECRET,
        "super_user_emails": "",
        "llm_api_key": "test",
        "llm_model": "test/model",
        "llm_daily_call_cap": 200,
    }
    return Settings(**{**base, **overrides})


def _app(pool: Any) -> FastAPI:
    app = FastAPI()
    app.state.db_pool = pool
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
    for module in (health, me, public, stats, suggestions):
        app.include_router(module.router)
    app.dependency_overrides[get_settings_dep] = lambda: _settings()
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=30)


def _token(user_id: str, issued: int = 0) -> dict[str, str]:
    claims = {"sub": user_id, "aud": "authenticated", "exp": int(time.time()) + 3600 + issued}
    return {"Authorization": "Bearer " + jwt.encode(claims, SECRET, algorithm="HS256")}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(auth, "_jwks", lambda settings: None)
    monkeypatch.setattr(worker, "_stopping", threading.Event())
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def world() -> str:
    url = load_world()
    # The world stops in October. Move its deadlines so gameweek 9 is always the next one.
    with psycopg.connect(url) as conn:
        conn.execute("update fpl.gameweeks set deadline_time = deadline_time + (now() - %s)", [FROZEN_NOW])
    return url


class TrackedPool(ConnectionPool):
    """Knows which connections are checked out.

    `pool_available == pool_size` cannot tell: `pool_size` also counts a connection still being opened.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.held: set[psycopg.Connection[Any]] = set()
        super().__init__(*args, **kwargs)

    def getconn(self, timeout: float | None = None) -> psycopg.Connection[Any]:
        conn = super().getconn(timeout)
        self.held.add(conn)
        return conn

    def putconn(self, conn: psycopg.Connection[Any]) -> None:
        # Before the return, because another thread may be given the connection straight after it.
        self.held.discard(conn)
        super().putconn(conn)


@pytest.fixture
def pool(world: str) -> Iterator[TrackedPool]:
    # A lock wait on the event loop would hang the test, so make it an error.
    with TrackedPool(
        world + "&options=-c%20lock_timeout%3D3000",
        min_size=1,
        max_size=4,
        kwargs={"row_factory": dict_row, "prepare_threshold": None},
        configure=set_search_path,
        open=True,
    ) as opened:
        yield opened


@contextmanager
def _connect(url: str) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(url + "&options=-c%20lock_timeout%3D3000", row_factory=dict_row) as conn:
        set_search_path(conn)
        yield conn


def _add_user(conn: psycopg.Connection[Any], user_id: str, entry_id: int) -> int:
    """A second account with the seeded squad. Returns its snapshot."""
    conn.execute("insert into auth.users (id, email, raw_user_meta_data) values (%s, 'b@example.com', '{}')", [user_id])
    conn.execute(
        "update public.profiles set fpl_entry_id = %s, last_active_at = now() where id = %s", [entry_id, user_id]
    )
    conn.execute("insert into tracked_entries (user_id, entry_id) values (%s, %s)", [user_id, entry_id])
    row = conn.execute(
        """
        insert into team_snapshots (entry_id, event, season_id, picks, bank, team_value, free_transfers,
          selling_prices, chips_available, chips_used, flags, created_by, content_hash)
        select %s, event, season_id, picks, bank, team_value, free_transfers, selling_prices,
               chips_available, chips_used, flags, %s, content_hash
          from team_snapshots where created_by = %s limit 1
        returning id
        """,
        [entry_id, user_id, USER_ID],
    ).fetchone()
    conn.commit()
    assert row
    return int(row["id"])


def _snapshot(conn: psycopg.Connection[Any]) -> TeamSnapshot:
    row = conn.execute("select * from team_snapshots where created_by = %s", [USER_ID]).fetchone()
    assert row
    order = {int(pick["element"]): int(pick["position"]) for pick in row["picks"]}
    players = conn.execute("select * from players where id = any(%s)", [list(order)]).fetchall()
    squad = [
        {
            "element": player["id"],
            "squad_position": order[player["id"]],
            "team_id": player["team_id"],
            "position_id": player["position_id"],
            "web_name": player["web_name"],
            "now_cost": player["now_cost"],
            "status": player["status"],
            "news": player["news"] or "",
        }
        for player in players
    ]
    return snapshot_from_row(row, squad_players=squad)


def _enqueue(conn: psycopg.Connection[Any], user_id: str = USER_ID, entry_id: int = ENTRY_ID, **kwargs: Any) -> Any:
    snap = conn.execute("select id from team_snapshots where created_by = %s", [user_id]).fetchone()
    assert snap
    args = {"snapshot_id": snap["id"], "trigger": "user_rerun", "weights": {"form": 1.0}, "data_version": None}
    return enqueue_run(conn, user_id=UUID(user_id), entry_id=entry_id, **{**args, **kwargs})


async def _ticks(until: asyncio.Future[Any]) -> int:
    """How often the event loop ran while the work was going on."""
    count = 0
    while not until.done():
        await asyncio.sleep(0.01)
        count += 1
    return count


# ---- waiting for the pool


class _FakePool:
    max_size = 2


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stands in for the pool. Records how many connections were out at once."""
    counts = [0, 0]
    lock = threading.Lock()

    @contextmanager
    def pooled(pool: Any = None, *, wait_s: float | None = None) -> Iterator[object]:
        with lock:
            counts[0] += 1
            counts[1] = max(counts)
        try:
            yield object()
        finally:
            with lock:
                counts[0] -= 1

    monkeypatch.setattr(deps, "pooled_connection", pooled)
    return counts


async def test_more_waiting_requests_than_threads_all_finish(held: list[int]) -> None:
    app = _app(_FakePool())

    @app.get("/slow")
    def slow(conn: object = Depends(db_conn)) -> dict[str, bool]:
        time.sleep(0.01)
        return {"ok": True}

    async with _client(app) as client:
        replies = await asyncio.gather(*(client.get("/slow") for _ in range(100)))
    assert {reply.status_code for reply in replies} == {200}
    assert held == [0, 2]


async def test_full_pool_is_a_plain_503_and_health_still_answers(
    monkeypatch: pytest.MonkeyPatch, held: list[int]
) -> None:
    monkeypatch.setattr(deps, "DB_WAIT_SECONDS", 0.1)
    app = _app(_FakePool())
    release = asyncio.Event()

    @app.get("/holds")
    async def holds(conn: object = Depends(db_conn)) -> dict[str, bool]:
        await release.wait()
        return {"ok": True}

    @app.get("/brief")
    async def brief(db: ShortDb = Depends(short_db)) -> int:
        return await db.run(lambda conn: 1)

    async with _client(app) as client:
        holders = [asyncio.create_task(client.get("/holds")) for _ in range(2)]
        while held[0] < 2:
            await asyncio.sleep(0.01)
        for path in ("/holds", "/brief"):
            refused = await client.get(path)
            assert (refused.status_code, refused.json()) == (503, {"detail": deps.BUSY_MESSAGE})
        assert (await client.get("/health")).json() == {"ok": True}
        release.set()
        assert [(await task).status_code for task in holders] == [200, 200]
        assert (await client.get("/brief")).json() == 1


async def test_pool_emptied_by_other_work_is_a_503(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def timed_out(pool: Any = None, *, wait_s: float | None = None) -> Iterator[object]:
        assert wait_s is not None and wait_s <= deps.DB_WAIT_SECONDS
        raise PoolTimeout("full")
        yield

    monkeypatch.setattr(deps, "pooled_connection", timed_out)
    async with _client(_app(_FakePool())) as client:
        assert (await client.get("/status")).status_code == 503


# ---- rate limits


@pytest.fixture
def planner(monkeypatch: pytest.MonkeyPatch, held: list[int]) -> None:
    async def fetch(*_args: Any) -> tuple[dict[str, Any], Any]:
        return {}, None

    async def plan(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True}

    def load(conn: Any, request: Any, claims: dict[str, Any], settings: Settings) -> dict[str, Any]:
        return {"id": claims["sub"], "super_user": auth.mark_super_user(request, claims, settings)}

    monkeypatch.setattr(suggestions, "fetch_entry_or_404", fetch)
    monkeypatch.setattr(suggestions, "suggest_plan", plan)
    monkeypatch.setattr(auth, "_load_user", load)


@pytest.mark.usefixtures("planner")
async def test_made_up_tokens_share_the_guest_limit() -> None:
    async with _client(_app(_FakePool())) as client:
        codes = []
        for number in range(12):
            headers = {} if number % 2 else {"Authorization": f"Bearer made-up-token-{number:030d}"}
            codes.append((await client.post("/suggestions", json={"entry_id": 1}, headers=headers)).status_code)
        assert codes == [200] * 10 + [429] * 2
        # A signed-in user on the same address has their own.
        signed_in = await client.post("/suggestions", json={"entry_id": 1}, headers=_token(USER_ID))
        assert signed_in.status_code == 200


@pytest.mark.usefixtures("planner")
async def test_a_refreshed_token_keeps_the_same_limit() -> None:
    async with _client(_app(_FakePool())) as client:

        async def ask(user_id: str, issued: int) -> int:
            headers = _token(user_id, issued)
            return (await client.post("/suggestions", json={"entry_id": 1}, headers=headers)).status_code

        assert [await ask(USER_ID, n) for n in range(11)] == [200] * 10 + [429]
        assert await ask(OTHER_USER, 0) == 200


# ---- work off the event loop


async def test_solves_leave_the_loop_free_and_run_two_at_a_time() -> None:
    running = [0, 0]
    lock = threading.Lock()

    def solve(value: int) -> int:
        with lock:
            running[0] += 1
            running[1] = max(running)
        time.sleep(0.1)
        with lock:
            running[0] -= 1
        return value

    work = asyncio.gather(*(run_solver(solve, n) for n in range(5)))
    assert await _ticks(work) > 5
    assert await work == [0, 1, 2, 3, 4]
    assert running[1] == 2


async def test_agent_run_leaves_the_loop_free(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def pooled() -> Iterator[object]:
        yield object()

    async def run_claimed(*_args: Any, **_kwargs: Any) -> None:
        time.sleep(0.2)

    monkeypatch.setattr(worker, "pooled_connection", pooled)
    monkeypatch.setattr(worker, "_claim", lambda conn: {"id": 1})
    monkeypatch.setattr(worker, "run_claimed", run_claimed)
    work = asyncio.ensure_future(worker.process_one(_settings()))
    assert await _ticks(work) > 5
    assert await work is True


async def test_stopped_worker_claims_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    claims: list[bool] = []

    async def idle(settings: Settings) -> bool:
        claims.append(True)
        return False

    monkeypatch.setattr(worker, "pooled_connection", lambda: pytest.fail("the pool is closing"))
    real = worker.process_one
    monkeypatch.setattr(worker, "process_one", idle)
    monkeypatch.setattr(worker, "_prune_once", lambda: None)
    task = asyncio.create_task(worker.poll_loop(_settings()))
    while not claims:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await real(_settings()) is False


# ---- against Postgres


@pytest.mark.db
async def test_guests_score_new_squads_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch, pool: ConnectionPool
) -> None:
    together = asyncio.Barrier(2)
    with pool.connection() as conn:
        first = _snapshot(conn)
    second = TeamSnapshot(**{**vars(first), "squad_players": [
        {**player, "squad_position": 16 - player["squad_position"]} for player in first.squad_players
    ]})

    async def reason(scored: Any, *, settings: Settings) -> str:
        # Both callers hold a model call here. The second one's counter update used to wait on the
        # first one's row lock, on the event loop, so neither could go on.
        await asyncio.wait_for(together.wait(), 10)
        return "A sentence."

    async def fetch(db: Any, settings: Any, entry_id: int) -> tuple[TeamSnapshot, Any]:
        return (first if entry_id == 1 else second), SimpleNamespace(teams=[])

    monkeypatch.setattr(services, "request_squad_score_reason", reason)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda payload, *_args: payload)
    monkeypatch.setattr(public, "fetch_entry_or_404", fetch)
    async with _client(_app(pool)) as client:
        replies = await asyncio.gather(client.get("/public/team/1"), client.get("/public/team/2"))
    assert [reply.status_code for reply in replies] == [200, 200]
    assert {reply.json()["squad_score_reason"] for reply in replies} == {"A sentence."}
    with pool.connection() as conn:
        used = conn.execute("select calls from llm_usage").fetchone()
        stored = conn.execute("select count(*) as n from squad_score_reasons").fetchone()
    assert (used, stored) == ({"calls": 2}, {"n": 2})


@pytest.mark.db
async def test_agent_runs_ask_the_model_at_the_same_time(monkeypatch: pytest.MonkeyPatch, world: str) -> None:
    together = asyncio.Barrier(2)

    async def explain(results: Any, settings: Any, *, allow_llm: bool) -> tuple[dict[str, str], str]:
        assert allow_llm
        await asyncio.wait_for(together.wait(), 60)
        return {key: "Text." for key in results}, "llm"

    monkeypatch.setattr(runner, "_explanations", explain)
    with _connect(world) as one, _connect(world) as two:
        _add_user(one, OTHER_USER, 2002)
        one.execute("delete from agent_runs")
        _enqueue(one)
        _enqueue(one, OTHER_USER, 2002)
        one.commit()
        runs = [claim_run(one, "a")]
        one.commit()
        runs.append(claim_run(two, "b"))
        two.commit()
        assert all(runs)
        await asyncio.gather(
            runner.run_claimed(one, runs[0], settings=_settings()),  # type: ignore[arg-type]
            runner.run_claimed(two, runs[1], settings=_settings()),  # type: ignore[arg-type]
        )
        rows = one.execute("select status, progress from agent_runs").fetchall()
        assert rows == [{"status": "succeeded", "progress": 100}] * 2
        assert one.execute("select count(*) as n from agent_suggestions").fetchone() == {"n": 6}
        assert one.execute("select calls from llm_usage").fetchone() == {"calls": 2}


@pytest.mark.db
async def test_suggestions_hold_no_connection_while_the_lineup_is_worked_out(
    monkeypatch: pytest.MonkeyPatch, pool: TrackedPool
) -> None:
    with pool.connection() as conn:
        snapshot = _snapshot(conn)
    waiting = threading.Event()
    answer = threading.Event()

    async def fetch(*_args: Any) -> tuple[dict[str, Any], Any]:
        return {}, SimpleNamespace(teams=[])

    def advise(players: list[Any], squad_players: list[Any], book: Any) -> dict[str, Any]:
        waiting.set()
        assert answer.wait(10)
        return {"starters": [player.id for player in players][:11]}

    monkeypatch.setattr(services, "fetch_entry_or_404", fetch)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *_args: snapshot)
    monkeypatch.setattr(services, "advise_lineup", advise)
    async with _client(_app(pool)) as client:
        asked = asyncio.create_task(client.post("/me/suggested-xi", headers=_token(USER_ID)))
        assert await asyncio.to_thread(waiting.wait, 10)
        assert not pool.held
        answer.set()
        reply = await asked
    assert reply.status_code == 200, reply.text
    with pool.connection() as conn:
        stored = conn.execute("select lineup from suggested_lineups").fetchone()
    assert stored == {"lineup": reply.json()}


@pytest.mark.db
async def test_guest_plan_and_status(monkeypatch: pytest.MonkeyPatch, pool: ConnectionPool) -> None:
    with pool.connection() as conn:
        snapshot = _snapshot(conn)
        conn.execute("delete from agent_runs")
        _enqueue(conn)

    async def fetch(*_args: Any) -> tuple[dict[str, Any], Any]:
        return {}, None

    monkeypatch.setattr(suggestions, "fetch_entry_or_404", fetch)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *_args: snapshot)
    async with _client(_app(pool)) as client:
        plan = await client.post("/suggestions", json={"entry_id": ENTRY_ID, "horizon": 5})
        status = await client.get("/status")
    assert plan.status_code == 200, plan.text
    assert plan.json()["horizon"] == 1
    assert len(plan.json()["xi"]) == 11
    assert status.json()["queue_depth"] == 1
    with pool.connection() as conn:
        expected = services.build_horizon_plan(
            conn, snapshot, weights=services.DEFAULT_WEIGHTS, horizon=1, lock_ids=[], exclude_ids=[]
        )
    assert expected and plan.json()["transfers"] == expected["transfers"]


@pytest.mark.db
async def test_stats_and_transfers_work_on_short_connections(
    monkeypatch: pytest.MonkeyPatch, pool: TrackedPool
) -> None:
    with pool.connection() as conn:
        snapshot = _snapshot(conn)
    picks = [
        {**pick, "is_captain": bool(pick["is_captain"]), "is_vice_captain": bool(pick["is_vice_captain"])}
        for pick in snapshot.picks
    ]
    weeks = [{"event": week, "points": 50, "total_points": 50, "overall_rank": 9} for week in (7, 8)]
    asked: list[int] = []

    class Fpl:
        def __init__(self, settings: Settings) -> None:
            pass

        async def __aenter__(self) -> Fpl:
            return self

        async def __aexit__(self, *exc: object) -> None:
            pass

        async def entry_picks(self, entry_id: int, event: int) -> PicksPayload:
            assert not pool.held
            asked.append(event)
            return PicksPayload.model_validate({"picks": picks, "active_chip": None, "entry_history": weeks[0]})

    async def fetch(*_args: Any) -> tuple[dict[str, Any], Any]:
        return {"picks": {"picks": picks}, "history": {"current": weeks, "chips": []}}, SimpleNamespace(teams=[])

    monkeypatch.setattr(stats, "FplClient", Fpl)
    monkeypatch.setattr(stats, "fetch_entry_or_404", fetch)
    monkeypatch.setattr(services, "fetch_entry_or_404", fetch)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *_args: snapshot)
    app = _app(pool)
    app.dependency_overrides[get_settings_dep] = lambda: _settings(llm_api_key="", llm_model="")
    async with _client(app) as client:
        headers = _token(USER_ID)
        squad = await client.get("/me/stats/squad", headers=headers)
        seasons = [await client.get("/me/stats/season", headers=headers) for _ in range(2)]
        advice = [await client.post("/me/suggested-transfers", headers=headers) for _ in range(2)]
    assert squad.json()["captaincy"]
    assert asked == [7, 8]
    assert len(seasons[0].json()["rows"]) == 2
    assert seasons[0].json() == seasons[1].json()
    assert advice[0].json()["source"] == "rating"
    assert advice[0].json() == advice[1].json()


@pytest.mark.db
async def test_importing_a_team_twice_at_once_queues_one_run(
    monkeypatch: pytest.MonkeyPatch, pool: ConnectionPool
) -> None:
    with pool.connection() as conn:
        snapshot = _snapshot(conn)
        snapshot.content_hash = "new-squad"
        conn.execute("delete from agent_runs")
    together = asyncio.Barrier(2)

    async def fetch(*_args: Any) -> tuple[dict[str, Any], Any]:
        await asyncio.wait_for(together.wait(), 10)
        return {}, None

    async def kickoff(settings: Settings) -> None:
        return None

    monkeypatch.setattr(me, "fetch_entry_or_404", fetch)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *_args: snapshot)
    monkeypatch.setattr(me, "kickoff", kickoff)
    async with _client(_app(pool)) as client:
        for path, method, body in (("/me/team", "PUT", {"entry_id": ENTRY_ID}), ("/me/team/import", "POST", {})):
            replies = await asyncio.gather(
                *(client.request(method, path, json=body, headers=_token(USER_ID)) for _ in range(2))
            )
            assert [reply.status_code // 100 for reply in replies] == [2, 2], replies[0].text
            assert len({reply.json()["run_id"] for reply in replies}) == 1
    with pool.connection() as conn:
        assert conn.execute("select count(*) as n from agent_runs").fetchone() == {"n": 1}


@pytest.mark.db
def test_racing_saves_share_the_snapshot_and_the_run(world: str) -> None:
    """The second insert starts while the first is still uncommitted, so both miss the early check."""
    with _connect(world) as one, _connect(world) as two:
        one.execute("delete from agent_runs")
        snapshot = _snapshot(one)
        one.commit()
        snapshot.content_hash = "new-squad"
        for save in (
            lambda conn: save_snapshot(conn, snapshot, UUID(USER_ID)),
            lambda conn: _enqueue(conn, snapshot_id=1),
        ):
            first = save(one)
            found: list[Any] = []
            late = threading.Thread(target=lambda save=save, found=found: found.append(save(two)))
            late.start()
            time.sleep(0.3)
            assert late.is_alive()
            one.commit()
            late.join(5)
            two.commit()
            assert found and found[0]["id"] == first["id"]


@pytest.mark.db
def test_a_worker_that_lost_its_run_cannot_change_it(world: str) -> None:
    with _connect(world) as conn:
        conn.execute("delete from agent_runs")
        _enqueue(conn)
        # The same worker id both times: one server can time out on a run and claim it again itself.
        old = claim_run(conn, "a")
        assert old
        update_progress(conn, old, stage="context", progress=5)
        conn.execute("update agent_runs set started_at = now() - interval '1 day'")
        new = claim_run(conn, "a")
        assert new and new["id"] == old["id"]
        conn.commit()
        with pytest.raises(RunTakenOver):
            update_progress(conn, old, stage="chips", progress=80)
        with pytest.raises(RunTakenOver):
            finish_run(conn, old, ok=False, error="late")
        asyncio.run(runner.run_claimed(conn, old, settings=_settings()))
        row = conn.execute("select status, locked_by, error, attempts from agent_runs").fetchone()
        assert row == {"status": "running", "locked_by": "a", "error": None, "attempts": 2}
        finish_run(conn, new, ok=True)
        assert conn.execute("select status from agent_runs").fetchone() == {"status": "succeeded"}
    assert worker.WORKER_ID.count("-") == 2


@pytest.mark.db
async def test_worker_finishes_a_run_whose_loop_and_pool_have_gone(
    monkeypatch: pytest.MonkeyPatch, world: str
) -> None:
    """Shutdown cancels the poll loop and closes the pool while a run is still in its thread."""
    with _connect(world) as conn:
        conn.execute("delete from agent_runs")
        _enqueue(conn)
    pool = ConnectionPool(world, min_size=1, max_size=1, kwargs={"row_factory": dict_row}, configure=set_search_path, open=True)
    started = threading.Event()
    real = runner.optimise_horizon

    def solve(*args: Any, **kwargs: Any) -> Any:
        started.set()
        time.sleep(0.2)
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "optimise_horizon", solve)
    monkeypatch.setattr(worker, "pooled_connection", lambda: deps.pooled_connection(pool))
    work = asyncio.create_task(worker.process_one(_settings(llm_api_key="", llm_model="")))
    while not (started.is_set() or work.done()):
        await asyncio.sleep(0.01)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    pool.close()
    deadline = time.monotonic() + 60
    status = ""
    while status != "succeeded" and time.monotonic() < deadline:
        await asyncio.sleep(0.2)
        with _connect(world) as conn:
            row = conn.execute("select status, error from agent_runs").fetchone()
        assert row
        status = row["status"]
    assert status == "succeeded"


@pytest.mark.db
async def test_one_bad_account_does_not_lose_the_other_reruns(
    monkeypatch: pytest.MonkeyPatch, world: str
) -> None:
    with _connect(world) as conn:
        _add_user(conn, OTHER_USER, 2002)
        conn.execute("delete from agent_runs")
        conn.execute("update public.profiles set last_active_at = now()")
        conn.commit()

        def enqueue(target: Any, **kwargs: Any) -> Any:
            # Everyone queued before this one is already visible to other connections.
            if str(kwargs["user_id"]) == USER_ID:
                kwargs["snapshot_id"] = 999_999
            return enqueue_run(target, **kwargs)

        async def drain() -> int:
            return 0

        monkeypatch.setattr(ingest_run, "enqueue_run", enqueue)
        monkeypatch.setattr(ingest_run, "connect", lambda *_args: _connect(world))
        monkeypatch.setattr(ingest_run, "drain_queue", drain)
        monkeypatch.setattr(ingest_run, "_prune", lambda: None)
        assert await ingest_run.job_agent_rerun() == 1
        rows = conn.execute("select user_id from agent_runs").fetchall()
        assert [str(row["user_id"]) for row in rows] == [OTHER_USER]
