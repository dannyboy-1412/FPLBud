"""Web news searches shared between users."""

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import FROZEN_NOW, SEASON
from psycopg.rows import dict_row

from api.chat.tools import news
from fplcore.chat.registry import strict_schema
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.settings import Settings

SAKA_LIKE = 13
COST = 0.02
DIGEST = {
    "summary": "He trained on Thursday.",
    "facts": [{"claim": "Fit to start", "source": "manager", "date": "2026-10-24"}],
    "sources": [],
}
CITED = [{"type": "url_citation", "url_citation": {"url": "https://www.bbc.co.uk/sport/x", "title": "BBC"}}]


@contextmanager
def _open() -> Iterator[Any]:
    """Commits on a clean exit, like the connections the runtime hands to tools."""
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        yield conn


def _sql(statement: str) -> list[dict[str, Any]]:
    with _open() as conn:
        cursor = conn.execute(statement)
        return cursor.fetchall() if cursor.description else []


@pytest.fixture(scope="module")
def world() -> None:
    load_world()


@pytest.fixture
def cache(world: None) -> None:
    _sql("delete from chat_news_cache")


class Web:
    """Stands in for the search provider and records what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.delay = 0.0
        self.status = 200
        self.digest: dict[str, Any] = DIGEST
        self.lock = threading.Lock()

    def reply(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            self.asked.append(json.loads(request.content)["messages"][1]["content"])
        time.sleep(self.delay)
        body = {
            "choices": [{"message": {"content": json.dumps(self.digest), "annotations": CITED}}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 100, "cost": COST},
        }
        return httpx.Response(self.status, json=body)


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Web:
    fake = Web()
    monkeypatch.setenv("CHAT_LLM_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_WEB_SEARCH_ENABLED", "true")
    monkeypatch.setenv("CHAT_NEWS_CACHE_MINUTES", "30")
    # get_settings is cached, so it would ignore these variables.
    monkeypatch.setattr(news, "get_settings", Settings)
    monkeypatch.setattr(news, "_warned", set())
    monkeypatch.setattr(news, "POLL_S", 0.05)
    monkeypatch.setattr(
        news,
        "client_factory",
        lambda settings: httpx.Client(
            base_url="https://search.test/", transport=httpx.MockTransport(fake.reply)
        ),
    )
    return fake


def _ctx(user: str = "a", *, hours: float | None = 48, open_conn: Any = _open) -> ToolContext:
    return ToolContext(
        user_id=user,
        entry_id=None,
        season_id=SEASON,
        weights={},
        snapshot_id=None,
        data_version=1,
        now=FROZEN_NOW,
        open_conn=open_conn,
        hours_to_deadline=hours,
    )


def _ask(ctx: ToolContext, query: str = "is he fit", **args: Any) -> ToolResult:
    return news._run(ctx, news.SearchNewsArgs(query=query, **args), None)


def _data(result: ToolResult) -> dict[str, Any]:
    assert result.ok and result.data is not None, result.error
    return result.data


def _age(minutes: int) -> None:
    _sql(f"update chat_news_cache set searched_at = searched_at - interval '{minutes} minutes'")


def _ttl_minutes() -> float:
    rows = _sql("select extract(epoch from expires_at - searched_at)::float8 / 60 as ttl from chat_news_cache")
    assert len(rows) == 1
    return float(rows[0]["ttl"])


def test_new_arguments_are_nullable_in_the_strict_schema() -> None:
    schema = strict_schema(news.SearchNewsArgs)
    assert schema["required"] == ["query", "player_id", "team"]
    assert schema["properties"]["player_id"]["type"] == ["integer", "null"]
    assert schema["properties"]["team"]["type"] == ["string", "null"]


def test_the_wait_and_a_full_search_fit_in_the_tool_timeout() -> None:
    assert news.search_news.timeout_s <= 45
    assert news.MAX_WAIT_S + news.SEARCH_TIMEOUT_S < news.search_news.timeout_s
    assert news.CLAIM_S > news.SEARCH_TIMEOUT_S


@pytest.mark.db
def test_a_second_user_gets_the_digest_free(cache: None, web: Web) -> None:
    first, second = _ctx("a"), _ctx("b")
    fresh = _data(_ask(first, "my secret reason for asking", player_id=SAKA_LIKE))
    _age(7)
    shared = _data(_ask(second, "will he start", player_id=SAKA_LIKE))
    assert len(web.asked) == 1
    assert first.spend.cost_usd == pytest.approx(COST)
    assert second.spend.cost_usd is None
    assert "searched" not in fresh
    assert shared["searched"] == "7 minutes ago"
    assert shared["searched_on"] == "2026-10-25"
    assert shared["facts"] == fresh["facts"]
    row = _sql("select p.web_name, t.name from players p join teams t on t.id = p.team_id where p.id = 13")[0]
    assert shared["about"] == f"{row['web_name']} ({row['name']})"
    assert row["web_name"] in web.asked[0] and row["name"] in web.asked[0]
    stored = json.dumps(_sql("select key, result from chat_news_cache"))
    for text in (web.asked[0], stored, json.dumps(shared)):
        assert "secret" not in text


@pytest.mark.db
def test_club_names_and_codes_share_one_search(cache: None, web: Web) -> None:
    club = _sql("select name, short_name from teams where id = 1")[0]
    _data(_ask(_ctx("a"), team=club["name"]))
    assert _data(_ask(_ctx("b"), team=club["short_name"].lower()))["about"] == club["name"]
    assert len(web.asked) == 1


@pytest.mark.db
def test_an_unknown_player_or_club_falls_back_to_the_query(cache: None, web: Web) -> None:
    assert _data(_ask(_ctx(), "Saka injury", player_id=99999))["query"] == "Saka injury"
    assert _data(_ask(_ctx(), "Atlantis lineup", team="Atlantis"))["query"] == "Atlantis lineup"
    assert "Saka injury" in web.asked[0] and "Atlantis lineup" in web.asked[1]


@pytest.mark.db
def test_free_text_is_shared_only_for_the_same_words_and_is_not_stored(cache: None, web: Web) -> None:
    _data(_ask(_ctx("a"), "Saka to Madrid?"))
    same = _data(_ask(_ctx("b"), "  saka TO   madrid "))
    assert same["query"] == "  saka TO   madrid ", "each user sees only their own wording"
    assert len(web.asked) == 1
    _data(_ask(_ctx("c"), "Saka to Barcelona"))
    assert len(web.asked) == 2
    assert "madrid" not in json.dumps(_sql("select key, result from chat_news_cache")).lower()


def test_punctuation_alone_makes_no_key() -> None:
    assert news._query_key("???", "2026-10-25") is None


@pytest.mark.db
def test_many_users_at_once_make_one_search(cache: None, web: Web) -> None:
    web.delay = 0.6
    users = [_ctx(str(i)) for i in range(6)]
    results: list[ToolResult] = []
    threads = [
        threading.Thread(target=lambda ctx=ctx: results.append(_ask(ctx, player_id=SAKA_LIKE)))
        for ctx in users
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert len(results) == 6 and all(result.ok for result in results)
    assert len(web.asked) == 1
    assert [ctx.spend.cost_usd for ctx in users].count(None) == 5


@pytest.mark.db
def test_no_connection_is_held_during_the_search(cache: None, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    open_now: list[int] = []

    @contextmanager
    def counted() -> Iterator[Any]:
        open_now.append(1)
        try:
            with _open() as conn:
                yield conn
        finally:
            open_now.pop()

    plain = web.reply

    def reply(request: httpx.Request) -> httpx.Response:
        assert not open_now
        return plain(request)

    monkeypatch.setattr(web, "reply", reply)
    monkeypatch.setattr(
        news,
        "client_factory",
        lambda settings: httpx.Client(base_url="https://search.test/", transport=httpx.MockTransport(reply)),
    )
    _data(_ask(_ctx(open_conn=counted), player_id=SAKA_LIKE))
    assert len(web.asked) == 1


@pytest.mark.db
def test_a_waiter_searches_itself_when_time_runs_out(
    cache: None, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "MAX_WAIT_S", 0.2)
    _data(_ask(_ctx("a"), player_id=SAKA_LIKE))
    _sql("update chat_news_cache set result = null")
    slow = _ctx("b")
    _data(_ask(slow, player_id=SAKA_LIKE))
    assert len(web.asked) == 2 and slow.spend.cost_usd == pytest.approx(COST)
    _data(_ask(_ctx("c"), player_id=SAKA_LIKE))
    assert len(web.asked) == 2, "the digest it paid for is shared too"


@pytest.mark.db
def test_a_dead_servers_claim_expires(cache: None, web: Web) -> None:
    _data(_ask(_ctx(), player_id=SAKA_LIKE))
    _sql("update chat_news_cache set result = null, expires_at = now() - interval '1 second'")
    _data(_ask(_ctx(), player_id=SAKA_LIKE))
    assert len(web.asked) == 2


@pytest.mark.db
def test_an_expired_digest_is_searched_again(cache: None, web: Web) -> None:
    _data(_ask(_ctx(), player_id=SAKA_LIKE))
    assert _ttl_minutes() == pytest.approx(30)
    _sql("update chat_news_cache set expires_at = now() - interval '1 second'")
    assert "searched" not in _data(_ask(_ctx(), player_id=SAKA_LIKE))
    assert len(web.asked) == 2


@pytest.mark.db
def test_near_the_deadline_digests_go_stale_sooner(cache: None, web: Web) -> None:
    _data(_ask(_ctx(hours=5), player_id=SAKA_LIKE))
    _age(11)
    assert "searched" in _data(_ask(_ctx(hours=5), player_id=SAKA_LIKE))
    assert "searched" in _data(_ask(_ctx(hours=-1), player_id=SAKA_LIKE)), "deadline has passed"
    assert "searched" not in _data(_ask(_ctx(hours=2), player_id=SAKA_LIKE))
    assert len(web.asked) == 2
    assert _ttl_minutes() == pytest.approx(10)


@pytest.mark.db
def test_a_digest_without_facts_is_kept_briefly_and_a_blank_one_not_at_all(cache: None, web: Web) -> None:
    web.digest = {"summary": "Nothing recent.", "facts": [], "sources": []}
    _data(_ask(_ctx(), player_id=SAKA_LIKE))
    assert _ttl_minutes() == pytest.approx(5)
    _sql("delete from chat_news_cache")
    web.digest = {"summary": "", "facts": [], "sources": []}
    _data(_ask(_ctx(), player_id=SAKA_LIKE))
    assert _sql("select * from chat_news_cache") == []


@pytest.mark.db
def test_a_failed_search_clears_its_claim(cache: None, web: Web) -> None:
    web.status = 502
    assert not _ask(_ctx(), player_id=SAKA_LIKE).ok
    assert _sql("select * from chat_news_cache") == []
    web.status = 200
    _data(_ask(_ctx(), player_id=SAKA_LIKE))


@pytest.mark.db
def test_a_failed_search_leaves_a_newer_claim_alone(cache: None, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    def taken_over(request: httpx.Request) -> httpx.Response:
        _sql("update chat_news_cache set searched_at = now() + interval '1 second'")
        return httpx.Response(502)

    monkeypatch.setattr(
        news,
        "client_factory",
        lambda settings: httpx.Client(base_url="https://search.test/", transport=httpx.MockTransport(taken_over)),
    )
    assert not _ask(_ctx(), player_id=SAKA_LIKE).ok
    assert len(_sql("select * from chat_news_cache")) == 1


@pytest.mark.db
def test_a_new_search_drops_long_expired_rows(cache: None, web: Web) -> None:
    _sql(
        "insert into chat_news_cache (key, expires_at) values "
        "('old', now() - interval '2 days'), ('recent', now() - interval '1 hour')"
    )
    _data(_ask(_ctx(), player_id=SAKA_LIKE))
    keys = {row["key"] for row in _sql("select key from chat_news_cache")}
    assert "old" not in keys and "recent" in keys and len(keys) == 2


@pytest.mark.db
def test_zero_minutes_turns_sharing_off(cache: None, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAT_NEWS_CACHE_MINUTES", "0")
    for _ in range(2):
        assert "about" in _data(_ask(_ctx(), player_id=SAKA_LIKE))
    assert len(web.asked) == 2 and _sql("select * from chat_news_cache") == []


@pytest.mark.db
def test_a_missing_table_still_searches_and_logs_once(
    cache: None, web: Web, caplog: pytest.LogCaptureFixture
) -> None:
    _sql("alter table chat_news_cache rename to chat_news_cache_gone")
    try:
        for _ in range(2):
            assert "about" in _data(_ask(_ctx(), player_id=SAKA_LIKE))
    finally:
        _sql("alter table chat_news_cache_gone rename to chat_news_cache")
    assert len(web.asked) == 2
    assert caplog.text.count("news cache unavailable") == 1


def _broken() -> Any:
    raise psycopg.OperationalError("down")


@pytest.mark.parametrize("open_conn", [None, _broken])
def test_no_database_means_a_plain_search(web: Web, open_conn: Callable[[], Any] | None) -> None:
    ctx = _ctx(open_conn=open_conn)
    assert _data(_ask(ctx, "Saka injury", player_id=SAKA_LIKE))["query"] == "Saka injury"
    assert "Saka injury" in web.asked[0]
    assert ctx.spend.cost_usd == pytest.approx(COST)
