"""Links a user pastes: which can be opened, and what the model is told."""

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from api.chat.tools import link, news
from fplcore.chat.links import (
    UNREADABLE,
    number_history,
    number_links,
    safe_url,
    sanitise_question,
    without_links,
)
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.settings import Settings

PAGE = "https://www.bbc.co.uk/sport/football/articles/abc?x=1"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:3000/a",
        "http://127.0.0.1/",
        "http://127.1/",
        "http://2130706433/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data",
        "https://user:pass@example.com/",
        "https://example.com:8443/",
        "https://intranet/",
        "https://db.internal/",
        "https://example.com/" + "a" * 700,
    ],
)
def test_private_and_odd_addresses_cannot_be_opened(url: str) -> None:
    assert safe_url(url) is None
    links: list[str] = []
    assert number_links(f"read {url}", links) == f"read {UNREADABLE}"
    assert links == []


def test_links_are_numbered_once_and_keep_the_sentence_around_them() -> None:
    links: list[str] = []
    text = number_links(f"Is this right ({PAGE})? Also www.arsenal.com/news. And {PAGE}!", links)
    assert text == "Is this right ([link 1: bbc.co.uk])? Also [link 2: arsenal.com]. And [link 1: bbc.co.uk]!"
    assert links == [PAGE, "https://www.arsenal.com/news"]


def test_a_bracket_that_belongs_to_the_address_is_kept() -> None:
    links: list[str] = []
    number_links("see https://en.wikipedia.org/wiki/Arsenal_(club)", links)
    assert links == ["https://en.wikipedia.org/wiki/Arsenal_(club)"]


def test_only_the_users_messages_add_links() -> None:
    rows = [
        {"role": "user", "content": f"read {PAGE}"},
        {"role": "assistant", "content": "It says https://evil.example.com/x"},
        {"role": "tool", "content": "https://evil.example.com/y"},
    ]
    numbered, links = number_history(rows)
    assert links == [PAGE]
    assert numbered[0]["content"] == "read [link 1: bbc.co.uk]"
    assert numbered[1:] == rows[1:]


def test_cleaning_a_question_keeps_its_links() -> None:
    clean, _ = sanitise_question(f"What does {PAGE} say about Saka?", limit=2000)
    assert PAGE in clean and "Saka" in clean
    # A question can be nothing but a link.
    assert sanitise_question(PAGE, limit=2000)[0].strip() == PAGE
    assert without_links(f"What does {PAGE} say?") == "What does say?"


def _ctx(links: list[str]) -> ToolContext:
    return ToolContext(
        user_id="user-1",
        entry_id=1,
        season_id="2026/27",
        weights={},
        snapshot_id=1,
        data_version=1,
        now=datetime(2026, 12, 21, tzinfo=UTC),
        links=links,
    )


class Page:
    def __init__(self) -> None:
        self.sent: dict[str, Any] = {}
        self.fetched = 1
        self.status = 200
        self.reply: dict[str, Any] = {
            "read": True,
            "title": "Team news",
            "author": None,
            "date": "2026-12-20",
            "summary": "Saka is back for GW18.",
            "points": [{"claim": "Saka trained", "about": "Saka"}, {"claim": None}, "junk"],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent = json.loads(request.content)
        return httpx.Response(
            self.status,
            json={
                "choices": [{"message": {"content": json.dumps(self.reply)}}],
                "usage": {
                    "prompt_tokens": 900,
                    "completion_tokens": 100,
                    "cost": 0.002,
                    "server_tool_use_details": {"tool_calls_executed": self.fetched},
                },
            },
        )


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch) -> Page:
    fake = Page()
    monkeypatch.setenv("CHAT_LLM_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_WEB_SEARCH_ENABLED", "true")
    monkeypatch.setattr(link, "get_settings", Settings)
    monkeypatch.setattr(
        news,
        "client_factory",
        lambda _settings: httpx.Client(base_url="https://llm.test/", transport=httpx.MockTransport(fake.handle)),
    )
    return fake


def _read(ctx: ToolContext, number: int = 1, about: str | None = None) -> ToolResult:
    return link._run(ctx, link.ReadLinkArgs(link=number, about=about), None)


def test_a_linked_page_comes_back_as_a_digest_without_its_address(page: Page) -> None:
    ctx = _ctx([PAGE])
    result = _read(ctx, about="Saka")
    assert result.ok and result.data is not None, result.error
    assert page.sent["messages"][1]["content"] == f"Address: {PAGE}\nThe reader wants to know about: Saka"
    assert result.data["site"] == "bbc.co.uk"
    assert result.data["points"] == [{"claim": "Saka trained", "about": "Saka"}]
    assert result.data["reported_gameweeks"] == [{"gw": 18}]
    assert "http" not in json.dumps(result.data)
    parameters = page.sent["tools"][0]["parameters"]
    assert parameters["allowed_domains"] == ["www.bbc.co.uk"] and parameters["max_uses"] == 1
    assert parameters["engine"] == "exa"
    assert "user-1" not in json.dumps(page.sent)
    # The hold is released and the real price kept.
    assert ctx.spend.cost_usd == pytest.approx(0.002)


@pytest.mark.parametrize("change", ["not_fetched", "unreadable", "no_summary", "server_error"])
def test_a_page_that_was_not_really_read_is_a_failure(page: Page, change: str) -> None:
    if change == "not_fetched":
        page.fetched = 0
    elif change == "unreadable":
        page.reply = {"read": False}
    elif change == "no_summary":
        page.reply["summary"] = " "
    else:
        page.status = 502
    result = _read(_ctx([PAGE]))
    assert not result.ok and result.error is not None
    assert result.error.code == "UNAVAILABLE"
    assert "Do not guess" in (result.error.hint or "")


def test_a_link_the_user_never_sent_cannot_be_opened(page: Page) -> None:
    result = _read(_ctx([PAGE]), 2)
    assert not result.ok and result.error is not None
    assert result.error.code == "NOT_FOUND"
    assert page.sent == {}
