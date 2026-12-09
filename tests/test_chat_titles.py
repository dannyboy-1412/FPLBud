import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest
import respx

from fplcore.chat import titles
from fplcore.constants import CHAT_MODEL
from fplcore.db import chat_repo
from fplcore.settings import Settings


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "llm_provider": "openrouter",
        "llm_api_key": "secret",
        "llm_model": "fallback/model",
        "llm_title_model": "cheap/model",
        "llm_base_url": "https://openrouter.ai/api/v1",
        "llm_timeout_seconds": 2,
        "llm_daily_call_cap": 200,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@contextmanager
def _conn() -> Iterator[object]:
    yield object()


def _stub_repo(
    monkeypatch: pytest.MonkeyPatch,
    *,
    claim: bool = True,
    cap: bool = True,
    opening: str | None = None,
) -> dict[str, list[str]]:
    seen: dict[str, list[str]] = {"claimed": [], "released": [], "saved": []}
    monkeypatch.setattr(titles.chat_repo, "opening_user_text", lambda *_a, **_k: opening)

    def take_claim(_conn: object, thread_id: str, user_id: str, source: str) -> bool:
        seen["claimed"].append(f"{thread_id}:{user_id}:{source}")
        return claim

    monkeypatch.setattr(titles.chat_repo, "claim_thread_title", take_claim)
    monkeypatch.setattr(titles.chat_repo, "try_title_cap", lambda *_a, **_k: cap)

    def release(_conn: object, thread_id: str, user_id: str) -> None:
        seen["released"].append(f"{thread_id}:{user_id}")

    def store(_conn: object, thread_id: str, user_id: str, title: str) -> None:
        seen["saved"].append(f"{thread_id}:{user_id}:{title}")

    monkeypatch.setattr(titles.chat_repo, "release_thread_title", release)
    monkeypatch.setattr(titles.chat_repo, "set_generated_title", store)
    return seen


def test_sanitise_title_strips_quotes_and_rejects_a_ramble() -> None:
    assert (
        titles.sanitise_title('  "Haaland vs Salah Captaincy." \n') == "Haaland vs Salah Captaincy"
    )
    assert titles.sanitise_title("") is None
    assert titles.sanitise_title("x" * 61) is None
    assert titles.sanitise_title("line\nwith a break") == "line with a break"
    ramble = "Should I captain Haaland or Salah this week given the fixtures and injuries across both sides?"
    assert len(ramble) > titles.TITLE_RAMBLE_CHARS
    assert titles.sanitise_title(ramble) is None


def test_sanitise_title_clips_a_slightly_long_title_at_a_word() -> None:
    raw = "Haaland vs Salah Captaincy Debate For This Gameweek Extra Pick"
    assert len(raw) > titles.TITLE_MAX_CHARS
    assert len(raw) <= titles.TITLE_RAMBLE_CHARS
    clipped = titles.sanitise_title(raw)
    assert clipped is not None
    assert len(clipped) <= titles.TITLE_MAX_CHARS
    assert " " in clipped
    assert raw.startswith(clipped)


def test_sanitise_title_rejects_control_characters() -> None:
    assert titles.sanitise_title("Haaland\x00Captaincy") is None


def test_title_source_collapses_whitespace_and_caps_length() -> None:
    assert titles.title_source("  captain \n haaland  ") == "captain haaland"
    assert len(titles.title_source("a" * 800)) == 500


def test_untitled_retries_the_truncated_opening_and_keeps_a_user_title() -> None:
    opening = "do analysis on morgan rogers and suggest replacements incase he blanks next week"
    truncated = opening[:60]
    assert chat_repo._untitled({"title": None, "title_generated": False}, opening) is True
    assert chat_repo._untitled({"title": truncated, "title_generated": False}, opening) is True
    assert chat_repo._untitled({"title": "My team notes", "title_generated": False}, opening) is False
    assert chat_repo._untitled({"title": truncated, "title_generated": True}, opening) is False
    assert chat_repo._untitled({"title": None, "title_generated": True}, opening) is False


@pytest.mark.asyncio
@respx.mock
async def test_request_title_sends_the_message_as_data() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "Haaland vs Salah Captaincy"}}]}
        )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=handler)
    question = "should i captain haaland or salah this week given fixtures?"
    title = await titles.request_title(_settings(), question)
    body = seen["body"]
    assert isinstance(body, dict)
    assert title == "Haaland vs Salah Captaincy"
    assert body["model"] == "cheap/model"
    assert body["max_tokens"] == 20
    assert body["temperature"] == 0.3
    assert body["reasoning"] == {"effort": "none"}
    assert question not in body["messages"][0]["content"]
    assert body["messages"][1] == {"role": "user", "content": question}
    assert seen["auth"] == "Bearer secret"


@pytest.mark.asyncio
@respx.mock
async def test_request_title_uses_the_chat_model_and_key_when_the_shared_ones_are_empty() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "Back Three"}}]})

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=handler)
    title = await titles.request_title(
        _settings(llm_api_key="", llm_model="", llm_title_model="", chat_llm_api_key="chat-secret"),
        "what should my back three be?",
    )
    body = seen["body"]
    assert title == "Back Three"
    assert isinstance(body, dict)
    assert body["model"] == CHAT_MODEL
    assert seen["auth"] == "Bearer chat-secret"


@pytest.mark.asyncio
@respx.mock
async def test_request_title_retries_without_reasoning_when_the_model_rejects_it() -> None:
    seen: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        has_reasoning = "reasoning" in body
        seen.append(has_reasoning)
        if has_reasoning:
            return httpx.Response(400, json={"error": {"message": "unknown field"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Haaland Captaincy"}}]})

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=handler)
    assert await titles.request_title(_settings(), "captain haaland?") == "Haaland Captaincy"
    assert seen == [True, False]


@pytest.mark.asyncio
@respx.mock
async def test_request_title_retries_empty_completion_with_more_tokens() -> None:
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(int(body["max_tokens"]))
        if body["max_tokens"] == 20:
            return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "Morgan Rogers Replacements"}}]}
        )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=handler)
    assert await titles.request_title(_settings(), "morgan rogers?") == "Morgan Rogers Replacements"
    assert seen == [20, 80]


@pytest.mark.asyncio
@respx.mock
async def test_request_title_ignores_reasoning_parts() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": [
                                {
                                    "type": "reasoning",
                                    "text": "Let me think at length about fixtures and form across many weeks.",
                                },
                                {"type": "text", "text": "Morgan Rogers Replacements"},
                            ]
                        }
                    }
                ]
            },
        )
    )
    assert await titles.request_title(_settings(), "morgan rogers?") == "Morgan Rogers Replacements"


@pytest.mark.asyncio
@respx.mock
async def test_request_title_falls_back_on_http_error(caplog: pytest.LogCaptureFixture) -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(503)
    )
    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        assert await titles.request_title(_settings(), "captain?") is None
    assert "http status=503" in caplog.text
    assert "captain?" not in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.asyncio
@respx.mock
async def test_request_title_falls_back_on_timeout(caplog: pytest.LogCaptureFixture) -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        side_effect=httpx.TimeoutException("t")
    )
    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        assert await titles.request_title(_settings(), "captain?") is None
    assert "TimeoutException" in caplog.text
    assert "captain?" not in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.asyncio
@respx.mock
async def test_request_title_logs_rejected_title(caplog: pytest.LogCaptureFixture) -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "x" * 61}}]})
    )
    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        assert await titles.request_title(_settings(), "captain?") is None
    assert "rejected_title" in caplog.text
    assert "captain?" not in caplog.text


@pytest.mark.asyncio
async def test_disabled_or_capped_title_is_not_requested(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []

    async def boom(*_args: object, **_kwargs: object) -> str:
        calls.append("request")
        return "Should Not Run"

    monkeypatch.setattr(titles, "request_title", boom)
    seen = _stub_repo(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        await titles.write_thread_title(_conn, _settings(llm_api_key=""), "thread", "user", "captain?")
        await titles.write_thread_title(
            _conn, _settings(llm_provider="other"), "thread", "user", "captain?"
        )

    def no_cap(*_args: object, **_kwargs: object) -> bool:
        calls.append("cap")
        return False

    monkeypatch.setattr(titles.chat_repo, "try_title_cap", no_cap)
    await titles.write_thread_title(_conn, _settings(), "thread", "user", "captain?")
    assert calls == ["cap"]
    assert seen["saved"] == []
    assert seen["released"] == ["thread:user"]
    assert "not_configured" in caplog.text
    assert "daily_cap" in caplog.text
    assert "captain?" not in caplog.text


@pytest.mark.asyncio
@respx.mock
async def test_write_thread_title_stores_one_short_title(monkeypatch: pytest.MonkeyPatch) -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": '"Haaland vs Salah Captaincy."'}}]}
        )
    )
    question = "should i captain haaland or salah this week given fixtures?"
    seen = _stub_repo(monkeypatch, opening=question)

    def shared_cap(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("a title must not spend the shared model cap")

    monkeypatch.setattr("fplcore.agent.runner.try_llm_cap", shared_cap)
    await titles.write_thread_title(
        _conn,
        _settings(),
        "thread-1",
        "user-1",
        question,
    )
    assert seen["claimed"] == [f"thread-1:user-1:{question}"]
    assert seen["saved"] == ["thread-1:user-1:Haaland vs Salah Captaincy"]
    assert seen["released"] == []


@pytest.mark.asyncio
async def test_write_thread_title_uses_the_opening_message_as_the_claim_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opening = "do analysis on morgan rogers and suggest replacements incase he blanks next week"
    seen = _stub_repo(monkeypatch, opening=opening)

    async def fake_request(_settings: Settings, text: str, **_kwargs: object) -> str:
        assert text == opening
        return "Morgan Rogers Replacements"

    monkeypatch.setattr(titles, "request_title", fake_request)
    await titles.write_thread_title(_conn, _settings(), "thread", "user", "who should i captain?")
    assert seen["claimed"] == [f"thread:user:{opening}"]
    assert seen["saved"] == ["thread:user:Morgan Rogers Replacements"]


@pytest.mark.asyncio
async def test_a_lost_claim_does_not_call_the_model(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    called = False

    async def request(*_args: object, **_kwargs: object) -> str:
        nonlocal called
        called = True
        return "Haaland vs Salah Captaincy"

    monkeypatch.setattr(titles, "request_title", request)
    _stub_repo(monkeypatch, claim=False)
    with caplog.at_level(logging.WARNING, logger="fplbud.chat"):
        await titles.write_thread_title(_conn, _settings(), "thread", "user", "captain?")
    assert called is False
    assert "claim_miss" in caplog.text
    assert "captain?" not in caplog.text


@pytest.mark.asyncio
async def test_write_thread_title_releases_the_claim_when_the_model_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _stub_repo(monkeypatch)

    async def fail(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(titles, "request_title", fail)
    await titles.write_thread_title(_conn, _settings(), "thread", "user", "captain?")
    assert seen["released"] == ["thread:user"]
    assert seen["saved"] == []
