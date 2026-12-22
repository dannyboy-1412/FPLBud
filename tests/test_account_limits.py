from types import SimpleNamespace
from typing import Any

import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import USER_ID
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from api.auth import mark_super_user
from api.limiter import is_super_request, limiter
from fplcore.db import chat_repo
from fplcore.limits import account_limits
from fplcore.settings import Settings

OWNER = "owner@example.com"


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "super_user_emails": f" {OWNER} , second@example.com",
        "chat_free_turns_per_day": 2,
        "chat_paid_turns_per_day": 4,
    }
    return Settings(**{**base, **overrides})


def test_plans_have_different_limits() -> None:
    settings = _settings()
    assert account_limits(settings, super_user=False, paid=False).turns_per_day == 2
    assert account_limits(settings, super_user=False, paid=True).turns_per_day == 4
    owner = account_limits(settings, super_user=True, paid=False)
    assert (owner.turns_per_day, owner.optimiser_per_hour, owner.global_cost_usd) == (None, None, None)


def test_only_the_signed_email_claim_makes_a_super_user() -> None:
    settings = _settings()

    def marked(claims: dict[str, Any]) -> bool:
        return mark_super_user(SimpleNamespace(state=SimpleNamespace()), claims, settings)  # type: ignore[arg-type]

    assert marked({"email": OWNER.upper()})
    assert not marked({"email": "x" + OWNER})
    assert not marked({"email": ""})
    assert not marked({"user_metadata": {"email": OWNER}})
    assert not _settings(super_user_emails="").is_super_user("")


def test_super_user_skips_the_request_rate_limit() -> None:
    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]

    @app.get("/limited-probe")
    @limiter.limit("1/minute", exempt_when=is_super_request)
    def probe(request: Request) -> dict[str, bool]:
        return {"ok": True}

    @app.middleware("http")
    async def mark(request: Request, call_next: Any) -> Any:
        request.state.super_user = request.headers.get("x-super") == "1"
        return await call_next(request)

    client = TestClient(app)
    assert [client.get("/limited-probe", headers={"x-super": "1"}).status_code for _ in range(3)] == [200, 200, 200]
    assert [client.get("/limited-probe").status_code for _ in range(2)] == [200, 429]


@pytest.mark.db
def test_daily_limit_follows_the_plan() -> None:
    url = load_world()
    import psycopg
    from psycopg.rows import dict_row

    settings = _settings()

    def ask(conn: Any, *, super_user: bool = False) -> dict[str, Any]:
        limits = account_limits(settings, super_user=super_user, paid=chat_repo.is_paid(conn, USER_ID))
        thread = chat_repo.create_thread(conn, USER_ID, "Limits")
        return chat_repo.claim_turn(
            conn,
            user_id=USER_ID,
            thread_id=str(thread["id"]),
            text="Who should I captain?",
            client_msg_id=None,
            client="web",
            prompt_version="v1",
            rules_version="v1",
            data_version=1,
            daily_cap=limits.turns_per_day,
            global_cap_usd=limits.global_cost_usd,
        )

    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        assert [ask(conn)["status"] for _ in range(3)] == ["start", "start", "capped"]

        conn.execute("insert into paid_accounts (user_id) values (%s)", [USER_ID])
        assert ask(conn)["turns_left"] == 1
        assert ask(conn)["turns_left"] == 0
        assert ask(conn)["status"] == "capped"

        conn.execute("update paid_accounts set paid_until = now() - interval '1 day'")
        assert not chat_repo.is_paid(conn, USER_ID)

        conn.execute("update chat_usage_global set cost_usd = 999")
        owner = [ask(conn, super_user=True) for _ in range(5)]
        assert [turn["status"] for turn in owner] == ["start"] * 5
        assert {turn["turns_left"] for turn in owner} == {None}
        assert chat_repo.consume_optimiser(conn, USER_ID, None)

        conn.execute("set role authenticated")
        assert conn.execute("select count(*) as n from paid_accounts").fetchone()["n"] == 0
        conn.rollback()


def test_a_failed_signing_key_fetch_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import auth

    calls: list[str] = []

    def get(url: str, **_kwargs: Any) -> Any:
        calls.append(url)
        if len(calls) == 1:
            raise OSError("down")
        return SimpleNamespace(raise_for_status=lambda: None)

    now = [1000.0]
    monkeypatch.setattr(auth, "_jwks_client", None)
    monkeypatch.setattr(auth, "_jwks_retry_at", 0.0)
    monkeypatch.setattr(auth.httpx, "get", get)
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now[0]))
    settings = _settings()
    settings.next_public_supabase_url = "https://project.supabase.test"
    assert auth._jwks(settings) is None
    assert auth._jwks(settings) is None and len(calls) == 1
    now[0] += auth.JWKS_RETRY_SECONDS + 1
    assert auth._jwks(settings) is not None
