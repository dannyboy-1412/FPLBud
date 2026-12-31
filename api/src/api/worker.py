from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from opentelemetry import trace
from psycopg import Connection

from fplcore.agent.queue import claim_run
from fplcore.agent.runner import run_claimed
from fplcore.db import pooled_connection
from fplcore.db.repos import prune_retention
from fplcore.settings import Settings

log = logging.getLogger("api.worker")
tracer = trace.get_tracer("api.worker")
# In a container the process id is the same on every server, so it cannot tell two of them apart.
WORKER_ID = f"api-{os.getpid()}-{uuid4().hex[:8]}"
# Each run holds a connection for as long as it solves. More than this wait their turn in the queue.
RUN_THREADS = 2
PRUNE_INTERVAL_SECONDS = 3600


_runs = ThreadPoolExecutor(max_workers=RUN_THREADS, thread_name_prefix="agent-run")
_stopping = threading.Event()


def _claim(conn: Connection) -> dict | None:
    run = claim_run(conn, WORKER_ID)
    conn.commit()
    return run


def _work_one(settings: Settings) -> bool:
    if _stopping.is_set():
        return False
    with pooled_connection() as conn:
        run = _claim(conn)
        if run is None:
            return False
        # Its own event loop in this thread: the solves and the SQL in a run are blocking.
        with tracer.start_as_current_span("agent.run", attributes={"agent.run_id": int(run["id"])}):
            asyncio.run(run_claimed(conn, run, settings=settings, worker_id=WORKER_ID))
        return True


async def process_one(settings: Settings) -> bool:
    """Claim and finish one run off the event loop, which every request and answer needs."""
    return await asyncio.get_running_loop().run_in_executor(_runs, _work_one, settings)


def _prune_once() -> None:
    with pooled_connection() as conn:
        counts = prune_retention(conn)
        conn.commit()
    log.info("pruned %s", counts)


async def poll_loop(settings: Settings) -> None:
    _stopping.clear()
    try:
        await _poll(settings)
    finally:
        # A run already started carries on in its thread and is saved, or is queued again once it
        # times out. Kickoffs still waiting must not reopen the pool that is about to close.
        _stopping.set()


async def _poll(settings: Settings) -> None:
    log.info("agent worker started as %s", WORKER_ID)
    last_prune = 0.0
    while True:
        try:
            worked = await process_one(settings)
        except Exception:
            log.exception("agent worker failed")
            worked = False
        now = time.monotonic()
        if now - last_prune >= PRUNE_INTERVAL_SECONDS:
            # Stamp the attempt before the query. A failure used to leave
            # last_prune at 0, so a missing chat_threads retried every poll
            # and blocked request handling on this loop.
            last_prune = now
            try:
                await asyncio.to_thread(_prune_once)
            except Exception:
                log.exception("retention prune failed")
        await asyncio.sleep(0 if worked else settings.agent_poll_interval_seconds)


async def _run_kickoff(settings: Settings) -> None:
    try:
        await process_one(settings)
    except Exception:
        log.exception("agent kickoff failed")


async def kickoff(settings: Settings) -> None:
    """Queue one agent pass without blocking the HTTP response.

    FastAPI runs sync background tasks in a worker thread, where
    ``asyncio.create_task`` raises and aborts the response. Scheduling from
    this coroutine keeps the work on the server loop.
    """
    asyncio.create_task(_run_kickoff(settings))
