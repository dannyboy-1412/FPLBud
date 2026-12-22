from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from api import worker


def test_worker_waiting_for_a_connection_leaves_the_loop_free(monkeypatch: pytest.MonkeyPatch) -> None:
    returned = threading.Event()
    freed: list[bool] = []

    @contextmanager
    def full_pool() -> Iterator[SimpleNamespace]:
        freed.append(returned.wait(timeout=2))
        yield SimpleNamespace(commit=lambda: None)

    monkeypatch.setattr(worker, "pooled_connection", full_pool)
    monkeypatch.setattr(worker, "claim_run", lambda conn, worker_id: None)

    async def scenario() -> bool:
        waiting = asyncio.create_task(worker.process_one(SimpleNamespace()))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        returned.set()
        return await waiting

    assert asyncio.run(scenario()) is False
    assert freed == [True]
