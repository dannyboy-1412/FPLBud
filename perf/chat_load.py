"""How many people can chat at once before the API slows down.

Runs the real chat runtime, registry, tools and database code against a throwaway Postgres, with a
scripted model that waits as long as a real one would. Nothing leaves the machine and nothing is
spent. The synthetic world has 40 players, so it is copied up to about 700 to give the lookups real work.
--db-latency-ms adds the round trip of a hosted database to every statement. The CPU is this machine's,
which is faster than a small Render instance: --cpu-factor burns extra time in each lookup to allow for it.

    TEST_DATABASE_URL=postgresql://...?sslmode=disable python -m perf.chat_load --users 30 --slots 8
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import psycopg
from evals.chat.world.load import load_world
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from api.chat import runtime as runtime_mod
from api.chat.runtime import ChatRuntime, Prepared, committed
from api.chat.tools import build_registry
from api.main import WORKER_THREADS
from fplcore import projections
from fplcore.chat.guard import IdentityFinaliser
from fplcore.chat.registry import ToolRegistry
from fplcore.chat.testing import text_turn, tool_turn
from fplcore.db import chat_repo, pooled_connection
from fplcore.settings import Settings

ROUNDS: list[list[tuple[str, dict[str, Any]]]] = [
    [("load_skill", {"name": "transfers"}), ("scout_my_squad", {}), ("get_gameweek_context", {})],
    [
        ("scout_targets", {"position": "MID", "max_price_m": None, "max_ownership": None, "player_ids": None}),
        ("scout_targets", {"position": "DEF", "max_price_m": None, "max_ownership": None, "player_ids": None}),
        ("get_captain_options", {}),
    ],
    [("get_player", {"player_id": 16, "horizon": 3}), ("get_fixtures", {"view": "ticker"})],
]


class ThinkingLlm:
    """Three rounds of lookups, then an answer, with a wait before each."""

    def __init__(self, think_s: float) -> None:
        self.think_s = think_s
        self.running = 0
        self.most = 0

    async def stream(self, messages: list[Any], *, tools: Any = None, on_text: Any = None, **_: Any) -> Any:
        asked = max(i for i, m in enumerate(messages) if m.role == "user" and not m.content.startswith("<"))
        done = sum(1 for m in messages[asked:] if m.role == "assistant")
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(self.think_s * random.uniform(0.6, 1.4))
        finally:
            self.running -= 1
        if tools and done < len(ROUNDS):
            return tool_turn(*[(f"c{done}{i}", name, args) for i, (name, args) in enumerate(ROUNDS[done])])
        if on_text is not None:
            on_text("Roll the transfer.")
        return text_turn("Roll the transfer.")


class SlowConnection(Connection[Any]):
    latency_s = 0.0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        if self.latency_s:
            time.sleep(self.latency_s)
        return super().execute(*args, **kwargs)


def _grow(conn: Any, copies: int) -> int:
    """Copy every player, with their stats and projections, under new ids."""
    tables = [("players", "id"), ("player_metrics", "player_id"), ("player_gameweek_stats", "player_id"),
              ("player_match_points", "player_id"), ("player_gw_points", "player_id")]
    for copy in range(1, copies + 1):
        for table, key in tables:
            conn.execute(
                f"""
                insert into {table}
                select (jsonb_populate_record(t, jsonb_build_object('{key}', t.{key} + %s))).* from {table} t
                 where t.{key} < 1000
                """,
                [copy * 1000],
            )
    # The world is frozen at one gameweek; a plan looks several ahead.
    row = conn.execute("select count(*) as n from players").fetchone()
    return int(row["n"])


def _burn(factor: float) -> Any:
    """Make every lookup use this many times its own CPU."""
    real = ToolRegistry._invoke

    async def slower(self: Any, tool: Any, ctx: Any, args: Any, name: str) -> Any:
        handler = tool.handler

        def heavy(*a: Any) -> Any:
            began = time.thread_time()
            result = handler(*a)
            until = time.thread_time() + (time.thread_time() - began) * (factor - 1)
            while time.thread_time() < until:
                pass
            return result

        return await real(self, replace(tool, handler=heavy), ctx, args, name)

    ToolRegistry._invoke = slower  # type: ignore[method-assign]


def _pct(values: list[float], share: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


async def run(args: argparse.Namespace) -> dict[str, Any]:
    url = load_world(args.url)
    SlowConnection.latency_s = args.db_latency_ms / 1000
    pools = [
        ConnectionPool(
            url, min_size=1, max_size=args.pool, connection_class=SlowConnection,
            kwargs={"row_factory": dict_row, "prepare_threshold": None}, open=True, timeout=30,
        )
        for _ in range(args.servers)
    ]
    settings = Settings(
        chat_max_concurrent_turns=args.slots, chat_queue_seconds=args.queue_seconds, chat_web_search_enabled=False,
        chat_queue_length=args.queue_length, db_pool_max_size=args.pool,
    )

    async def nothing(*_a: Any, **_k: Any) -> None:
        return None

    runtime_mod.refresh_published_squad = nothing  # type: ignore[assignment]
    runtime_mod.write_thread_title = nothing  # type: ignore[assignment]
    projections.next_gw_id = lambda *_a, **_k: 9  # the gameweek the synthetic world has projections for
    if args.cpu_factor > 1:
        _burn(args.cpu_factor)
    llm = ThinkingLlm(args.think)
    servers = [
        ChatRuntime(
            settings=settings, open_conn=committed(pool), llm=llm, finaliser=IdentityFinaliser(),
            tools=build_registry(committed(pool), settings, db_slots=max(1, args.pool - 2)),
        )
        for pool in pools
    ]
    users = [f"00000000-0000-0000-0001-{n:012d}" for n in range(args.users)]
    with pooled_connection(pools[0]) as conn:
        season = conn.execute("select id from seasons limit 1").fetchone()
        assert season is not None
        players = _grow(conn, args.copies)
        for user in users:
            conn.execute("insert into auth.users (id, email) values (%s, %s)", [user, f"{user}@x"])
            conn.execute(
                """
                insert into team_snapshots
                select (jsonb_populate_record(s, jsonb_build_object(
                         'id', (select max(id) + 1 from team_snapshots), 'created_by', %s::text))).*
                  from team_snapshots s order by id limit 1
                """,
                [user],
            )
        conn.commit()
    with psycopg.connect(url, autocommit=True) as raw:
        raw.execute("analyze")

    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(WORKER_THREADS))
    lags: list[float] = []
    waits: list[float] = []
    stop = threading.Event()

    async def watch_loop() -> None:
        while not stop.is_set():
            before = time.perf_counter()
            await asyncio.sleep(0.02)
            lags.append(time.perf_counter() - before - 0.02)

    def dashboard() -> None:
        """Someone loading the dashboard while all this goes on: how long do they wait for a connection?"""
        while not stop.is_set():
            for pool in pools:
                before = time.perf_counter()
                with pooled_connection(pool) as conn:
                    waits.append(time.perf_counter() - before)
                    conn.execute("select 1")
            time.sleep(0.05)

    totals: list[float] = []
    queued: list[float] = []
    outcome: dict[str, int] = {}
    most_active = 0

    async def one(index: int) -> None:
        nonlocal most_active
        await asyncio.sleep(random.uniform(0, args.spread))
        runtime = servers[index % len(servers)]
        user = users[index]

        def thread() -> str:
            with runtime.open_conn() as conn:
                return str(chat_repo.create_thread(conn, user)["id"])

        thread_id = await asyncio.to_thread(thread)
        began = time.perf_counter()
        prepared = await runtime.prepare(
            user_id=user, thread_id=thread_id, text="Suggest transfers", client_msg_id=None, client="load"
        )
        if not isinstance(prepared, Prepared):
            outcome[prepared.code] = outcome.get(prepared.code, 0) + 1
            return
        waited = 0.0 if prepared.active else None
        result = "?"
        failed_tools = 0
        async for event in runtime.events(prepared):
            name = type(event).__name__
            if waited is None and name == "StatusEvent" and event.phase != "queued":  # type: ignore[union-attr]
                waited = time.perf_counter() - began
            if name == "ToolEnd" and not event.ok:  # type: ignore[union-attr]
                failed_tools += 1
            if name == "ErrorEvent":
                result = event.code  # type: ignore[union-attr]
            if name == "DoneEvent" and event.status != "error":  # type: ignore[union-attr]
                result = event.status  # type: ignore[union-attr]
        outcome[result] = outcome.get(result, 0) + 1
        outcome["failed_tools"] = outcome.get("failed_tools", 0) + failed_tools
        if result == "ok":
            totals.append(time.perf_counter() - began - (waited or 0))
            queued.append(waited or 0)

    watcher = asyncio.create_task(watch_loop())
    visitor = threading.Thread(target=dashboard, daemon=True)
    visitor.start()
    began = time.perf_counter()
    await asyncio.gather(*[one(i) for i in range(args.users)])
    took = time.perf_counter() - began
    stop.set()
    await watcher
    await asyncio.to_thread(visitor.join, 5)
    with pooled_connection(pools[0]) as conn:
        left = conn.execute("select count(*) as n from chat_slots").fetchone()
        stuck = conn.execute("select count(*) as n from chat_turns where status = 'running'").fetchone()
    for pool in pools:
        pool.close()
    assert left is not None and stuck is not None
    return {
        "users": args.users, "slots": args.slots, "servers": args.servers, "players": players, "pool": args.pool,
        "outcome": outcome, "took_s": round(took, 1), "most_model_calls_at_once": llm.most,
        "answer_s": {"p50": round(_pct(totals, 0.5), 2), "p95": round(_pct(totals, 0.95), 2)},
        "in_line_s": {"mean": round(statistics.mean(queued), 2) if queued else 0, "p95": round(_pct(queued, 0.95), 2)},
        "event_loop_lag_ms": {"p99": round(_pct(lags, 0.99) * 1000), "max": round(max(lags, default=0) * 1000)},
        "dashboard_connection_wait_ms": {
            "p50": round(_pct(waits, 0.5) * 1000), "p95": round(_pct(waits, 0.95) * 1000),
            "max": round(max(waits, default=0) * 1000),
        },
        "slots_left_behind": left["n"], "turns_left_running": stuck["n"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("TEST_DATABASE_URL"))
    parser.add_argument("--users", type=int, default=30)
    parser.add_argument("--slots", type=int, default=8)
    parser.add_argument("--servers", type=int, default=1)
    parser.add_argument("--pool", type=int, default=8)
    parser.add_argument("--think", type=float, default=1.0, help="seconds the model thinks before each reply")
    parser.add_argument("--spread", type=float, default=2.0, help="seconds over which people press send")
    parser.add_argument("--queue-seconds", type=float, default=30)
    parser.add_argument("--queue-length", type=int, default=40)
    parser.add_argument("--db-latency-ms", type=float, default=2)
    parser.add_argument("--copies", type=int, default=16, help="extra copies of the 40 synthetic players")
    parser.add_argument("--cpu-factor", type=float, default=1, help="how many times slower the real host's CPU is")
    logging.basicConfig(level=logging.ERROR)
    print(json.dumps(asyncio.run(run(parser.parse_args())), indent=1))


if __name__ == "__main__":
    main()
