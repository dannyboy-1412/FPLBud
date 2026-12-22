from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from typing import Any, Concatenate, ParamSpec, TypeVar

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import contextmanager_in_threadpool, run_in_threadpool
from psycopg import Connection
from psycopg_pool import ConnectionPool, PoolTimeout

from fplcore.db import pooled_connection
from fplcore.settings import Settings, get_settings

P = ParamSpec("P")
T = TypeVar("T")

DB_WAIT_SECONDS = 5.0
BUSY_MESSAGE = "FPLBud is busy right now. Try again in a moment."


def get_settings_dep() -> Settings:
    return get_settings()


def _busy() -> HTTPException:
    return HTTPException(status_code=503, detail=BUSY_MESSAGE)


def _gate(app: FastAPI) -> asyncio.Semaphore:
    """One seat per pooled connection. Kept per event loop, because a semaphore belongs to one."""
    loop = asyncio.get_running_loop()
    held = getattr(app.state, "db_gate", None)
    if held is None or held[0] is not loop:
        held = (loop, asyncio.Semaphore(app.state.db_pool.max_size))
        app.state.db_gate = held
    return held[1]


@asynccontextmanager
async def _seat(app: FastAPI) -> AsyncGenerator[float, None]:
    """Queue for the pool on the event loop, and yield the seconds left to wait for a connection.

    Queueing in the worker threads let 40 waiting requests take every thread, and then the
    requests that held the connections could not run to give them back.
    """
    gate = _gate(app)
    started = time.monotonic()
    try:
        await asyncio.wait_for(gate.acquire(), DB_WAIT_SECONDS)
    except TimeoutError:
        raise _busy() from None
    try:
        # Chat and the agent worker use the same pool without a seat, so it can still be full.
        yield max(DB_WAIT_SECONDS - (time.monotonic() - started), 0.1)
    finally:
        gate.release()


@contextmanager
def _borrow(pool: ConnectionPool, wait_s: float) -> Generator[Connection, None, None]:
    try:
        with pooled_connection(pool, wait_s=wait_s) as conn:
            yield conn
    except PoolTimeout:
        raise _busy() from None


async def db_conn(request: Request) -> AsyncGenerator[Connection, None]:
    """A connection held until the response is sent. Routes that wait on HTTP use `short_db`."""
    async with _seat(request.app) as wait_s:
        async with contextmanager_in_threadpool(_borrow(request.app.state.db_pool, wait_s)) as conn:
            yield conn


class ShortDb:
    """Runs database work in a worker thread, on a connection that goes back straight after."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def run(self, work: Callable[Concatenate[Any, P], T], *args: P.args, **kwargs: P.kwargs) -> T:
        def call(wait_s: float) -> T:
            with _borrow(self._app.state.db_pool, wait_s) as conn:
                return work(conn, *args, **kwargs)

        async with _seat(self._app) as wait_s:
            return await run_in_threadpool(call, wait_s)


def short_db(request: Request) -> ShortDb:
    return ShortDb(request.app)
