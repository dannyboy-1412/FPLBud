"""Saving planning settings rebuilds the plans, with or without the retired weights."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import current_user
from api.deps import db_conn, get_settings_dep
from api.limiter import limiter
from api.routers import me
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.settings import Settings


class _Conn:
    def __init__(self) -> None:
        self.saved: list[Any] = []

    def execute(self, sql: str, params: list[Any] | None = None) -> _Conn:
        self.row: dict[str, Any] = {"id": 7}
        if "from public.profiles" in sql:
            self.row = {
                "weights": DEFAULT_WEIGHTS, "default_horizon": 3, "max_hits": 1, "fpl_entry_id": 11,
            }
        if "update public.profiles" in sql:
            self.saved = list(params or [])
        return self

    def fetchone(self) -> dict[str, Any]:
        return self.row

    def commit(self) -> None:
        return None


@pytest.mark.parametrize(("body", "runs"), [({"default_horizon": 5, "max_hits": 2}, 1), ({}, 0)])
def test_saving_settings_reruns_the_agent(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, int], runs: int
) -> None:
    queued: list[dict[str, Any]] = []

    def enqueue(_conn: Any, **values: Any) -> dict[str, int]:
        queued.append(values)
        return {"id": 1}

    monkeypatch.setattr(me, "enqueue_run", enqueue)
    monkeypatch.setattr(me, "kickoff", lambda _settings: None)
    conn = _Conn()
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(me.router)
    app.dependency_overrides[db_conn] = lambda: conn
    app.dependency_overrides[current_user] = lambda: {"id": "u1"}
    app.dependency_overrides[get_settings_dep] = lambda: Settings()

    assert TestClient(app).put("/me", json=body).status_code == 200
    assert len(queued) == runs
    assert conn.saved[1:3] == ([5, 2] if body else [3, 1])
