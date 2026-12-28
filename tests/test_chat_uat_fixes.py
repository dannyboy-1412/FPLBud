"""Misses found by putting everyday questions through the chat on 27 December 2026."""

import asyncio
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import CAPTAIN_ID, FROZEN_NOW, SEASON, USER_ID
from psycopg.rows import dict_row

from api.chat.mentions import add_clock
from api.chat.tools import live, market
from api.chat.tools.insights import get_insights
from api.chat.tools.leaders import rank_players
from api.chat.tools.reading import coverage_note
from api.chat.tools.season import get_my_season, season_view
from fplcore.chat.evidence import decision_kind
from fplcore.chat.guard import corpus_from_turn, fallback_from_results, grounding_check
from fplcore.chat.knowledge import TOPICS, explain
from fplcore.chat.names import NameRecord, match_query, mentioned_in
from fplcore.chat.registry import BoundTool, strict_schema
from fplcore.chat.types import Corpus, Message, ToolCall, ToolContext, ToolResult
from fplcore.client import FplClient, FplNotFoundError
from fplcore.models import Element, Entry, EntryHistory
from fplcore.settings import Settings
from fplcore.stats.live import day_label
from fplcore.stats.market import price_pressure


def _corpus(*, results: list[ToolResult] | None = None, asked: str = "") -> Corpus:
    return corpus_from_turn(
        context_text="",
        context_ids=set(),
        names={},
        gws={18},
        results=list(results or []),
        canary="",
        prompt_text="",
        fallback_text="fallback",
        user_text=asked,
    )


def test_an_answer_may_say_when_chips_expire() -> None:
    card = ToolResult(ok=True, data=dict(explain("chips") or {}))
    answer = "First-half chips expire after GW19. The new set opens in GW 20 and lasts to GW38."
    assert grounding_check(answer, _corpus(results=[card])).ok


def test_an_answer_may_repeat_a_gameweek_the_user_asked_about() -> None:
    assert grounding_check("Nothing is listed for GW31 yet.", _corpus(asked="any doubles in gameweeks 30 to 32?")).ok
    assert grounding_check("Nothing is listed for GW31 yet.", _corpus()).hard_fail


def _fixtures_and_a_result() -> ToolResult:
    weeks = [{"gw": gw} for gw in range(18, 23)]
    return ToolResult(ok=True, data={"fixtures": weeks, "results": [{"gw": 16, "score": "2-1"}]})


@pytest.mark.parametrize("run", ["GW18-22", "GW18–22", "gameweeks 18 – 22", "the next five (18-22)"])
def test_a_run_of_gameweeks_is_not_a_score(run: str) -> None:
    assert grounding_check(f"Arsenal have the best run over {run}.", _corpus(results=[_fixtures_and_a_result()])).ok


@pytest.mark.parametrize("claim", ["They won GW18 - 3-1.", "They won 3-1.", "Good fixtures in GW18-29."])
def test_a_made_up_score_or_gameweek_beside_one_is_still_caught(claim: str) -> None:
    assert grounding_check(claim, _corpus(results=[_fixtures_and_a_result()])).hard_fail


def test_an_empty_fallback_does_not_promise_facts_it_has_not_got() -> None:
    assert "Here is what I can see" not in fallback_from_results([])


def test_rule_cards_match_the_game() -> None:
    assert "90 minutes before the first kickoff" in TOPICS["deadlines"]
    scoring = TOPICS["scoring"]
    for rule in ("goalkeeper 10, defender 6, midfielder 5, forward 4", "Penalty save: 5", "Every 3 saves: 1"):
        assert rule in scoring
    assert "vice-captain" in TOPICS["substitutions"]


def _palmers() -> list[NameRecord]:
    return [
        NameRecord(154, "Palmer", "Cole", "Palmer", "CHE", "MID", 10.0, minutes=1348, owned=16.6),
        NameRecord(301, "Palmer", "Alex", "Palmer", "IPS", "GKP", 4.0, minutes=0, owned=2.8),
    ]


def test_a_shared_surname_means_the_player_who_plays() -> None:
    found = mentioned_in("Should I buy Palmer?", _palmers())
    assert found.resolved == {154: "Palmer"}
    assert "AMBIGUOUS" not in found.line and "assumed, namesakes: 301 IPS" in found.line


def test_a_shared_surname_means_the_one_in_the_squad() -> None:
    assert mentioned_in("Should I sell Palmer?", _palmers(), {301}).resolved == {301: "Palmer"}


def test_two_regulars_with_one_surname_are_still_a_question() -> None:
    players = [
        NameRecord(1, "Gomez", "A", "Gomez", "BHA", "MID", 5.0, minutes=1200, owned=6.8),
        NameRecord(2, "Gomez", "B", "Gomez", "LIV", "DEF", 5.0, minutes=900, owned=3.0),
    ]
    assert 'AMBIGUOUS "Gomez"' in mentioned_in("Is Gomez any good?", players).line


def test_the_question_back_can_name_the_players_it_is_about() -> None:
    players = [
        NameRecord(108, "Johnson", "Brennan", "Johnson", "CRY", "MID", 6.0, minutes=900, owned=2.0),
        NameRecord(260, "Johnson", "Ben", "Johnson", "IPS", "DEF", 4.0, minutes=800, owned=1.0),
    ]
    found = mentioned_in("johnson or wilson?", players)
    assert "108 Brennan Johnson CRY MID" in found.line
    assert found.options == {108: "Johnson", 260: "Johnson"} and not found.resolved


def _fernandes() -> list[NameRecord]:
    return [
        NameRecord(426, "B.Fernandes", "Bruno", "Borges Fernandes", "MUN", "MID", 11.7, minutes=1350, owned=21.0),
        NameRecord(525, "Fernandes", "Mateus", "Fernandes", "TOT", "MID", 5.0, minutes=874, owned=0.6),
    ]


@pytest.mark.parametrize("asked", ["Bruno Fernandes", "bruno fernandes", "B.Fernandes", "B Fernandes"])
def test_the_name_everyone_uses_finds_the_player(asked: str) -> None:
    assert mentioned_in(f"What is the ownership of {asked}?", _fernandes()).resolved == {426: "B.Fernandes"}
    assert [player.player_id for player in match_query(asked, _fernandes())] == [426]


def test_mateus_is_still_found_by_his_own_name() -> None:
    assert mentioned_in("Is Mateus Fernandes any good?", _fernandes()).resolved == {525: "Fernandes"}


def test_the_date_goes_into_this_questions_context() -> None:
    messages = [
        Message(role="system", content="s"),
        Message(role="user", content="<context>\nSQUAD\n</context>"),
        Message(role="user", content="did he score today?"),
    ]
    add_clock(messages, datetime(2026, 12, 27, 1, 50, tzinfo=UTC))
    assert "NOW: Sunday 27 December 2026, 01:50 UTC\n</context>" in messages[1].content
    assert messages[2].content == "did he score today?"


def _mover(player_id: int, owned: float, net: int) -> dict[str, Any]:
    return {
        "id": player_id,
        "web_name": f"P{player_id}",
        "team_short": "ARS",
        "position_id": 3,
        "now_cost": 50,
        "selected_by_percent": owned,
        "transfers_in_event": max(net, 0),
        "transfers_out_event": max(-net, 0),
    }


def test_a_player_nobody_owns_does_not_lead_the_price_risers() -> None:
    result = price_pressure(
        [_mover(1, 0.1, 1_000), _mover(2, 29.0, 67_000), _mover(3, 0.2, -500)], total_managers=11_000_000
    )
    assert [row["id"] for row in result["likely_to_rise"]] == [2, 1]
    assert [row["id"] for row in result["likely_to_fall"]] == [3]


# ---------- the season tool ----------


def _entry() -> Entry:
    leagues = {
        "classic": [
            {"name": "Overall", "league_type": "s", "entry_rank": 900, "entry_last_rank": 950, "rank_count": 9000},
            {"name": "Work", "league_type": "x", "entry_rank": 3, "entry_last_rank": 5, "rank_count": 22},
        ],
        "h2h": [],
    }
    return Entry(
        id=1,
        name="Team",
        summary_overall_rank=250_448,
        current_event=3,
        last_deadline_bank=9,
        last_deadline_value=1036,
        leagues=leagues,
    )


def _history() -> EntryHistory:
    rows = [(1, 86, 2), (2, 40, 16), (3, 12, 9)]
    return EntryHistory.model_validate(
        {
            "current": [
                {"event": gw, "points": points, "total_points": 126, "overall_rank": 900 + gw, "points_on_bench": bench}
                for gw, points, bench in rows
            ],
            "chips": [{"name": "bboost", "event": 1}],
            "past": [{"season_name": "2025/26", "total_points": 2141, "rank": 1_636_767}],
        }
    )


def _gameweeks() -> dict[int, dict[str, Any]]:
    return {gw: {"id": gw, "finished": gw < 3, "average_entry_score": 50} for gw in (1, 2, 3)}


def test_the_season_leaves_a_live_gameweek_out_of_best_and_worst() -> None:
    view = season_view(_entry(), _history(), _gameweeks())
    assert view["overall_rank"] == 250_448
    assert view["last_gameweek"]["gw"] == 2
    assert view["finished_gameweeks"]["worst"] == {"gw": 2, "points": 40}
    assert view["finished_gameweeks"]["bench_points_total"] == 18
    assert view["gameweeks"][0]["chip"] == "bboost"
    assert view["gameweeks"][2]["still_being_played"] is True
    assert view["gameweeks"][2]["average"] is None


def test_only_leagues_managers_made_are_mini_leagues() -> None:
    leagues = season_view(_entry(), _history(), _gameweeks())["mini_leagues"]
    assert leagues == [{"name": "Work", "type": "classic", "rank": 3, "of": 22, "moved": 2}]


@contextmanager
def _open() -> Iterator[Any]:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        yield conn


@pytest.mark.parametrize(
    ("kickoff_day", "said"), [(26, "Saturday 26 December (yesterday)"), (27, "(today)"), (28, "(tomorrow)")]
)
def test_a_match_day_is_named_from_today(kickoff_day: int, said: str) -> None:
    now = datetime(2026, 12, 27, 1, 50, tzinfo=UTC)
    assert said in day_label(datetime(2026, 12, kickoff_day, 20, tzinfo=UTC), now)


def test_a_figure_for_a_named_player_is_a_lookup_and_not_advice() -> None:
    call = ToolCall(id="c", name="scout_targets", arguments={"position": "MID", "player_ids": [426]}, raw_arguments="{}")
    ran = [(call, ToolResult(ok=True, data={}))]
    assert decision_kind(ran, "What is the ownership of Bruno Fernandes?", names_player=True) is None
    assert decision_kind(ran, "Should I buy Bruno Fernandes?", names_player=True) == "transfers"


def _element(player_id: int, **totals: Any) -> Element:
    row: dict[str, Any] = {
        "id": player_id, "code": player_id, "web_name": "x", "team": 1, "element_type": 4, "status": "a",
        "now_cost": 150, "cost_change_event": 1, "cost_change_start": 2, "selected_by_percent": 60.0,
        "transfers_in_event": 900_000, "transfers_out_event": 0, "form": 5, "points_per_game": 5,
        "total_points": 90, "minutes": 1400, "starts": 16, "expected_goals": 5, "expected_assists": 5,
        "expected_goal_involvements": 10, "expected_goals_conceded": 10,
    }
    return Element.model_validate({**row, **totals})


class FakeFpl:
    down = False
    asked: list[int] = []
    totals: dict[int, dict[str, Any]] = {CAPTAIN_ID: {}}

    async def __aenter__(self) -> "FakeFpl":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def bootstrap_static(self, *, retries: int = 3) -> Any:
        if self.down:
            raise FplNotFoundError("bootstrap")
        return SimpleNamespace(elements=[_element(player_id, **row) for player_id, row in self.totals.items()])

    async def entry(self, entry_id: int) -> Entry:
        if self.down:
            raise FplNotFoundError("entry")
        self.asked.append(entry_id)
        return _entry()

    async def entry_history(self, entry_id: int) -> EntryHistory:
        return _history()


def _ctx(*, has_team: bool = True) -> ToolContext:
    return ToolContext(
        user_id=USER_ID,
        entry_id=None,
        season_id=SEASON,
        weights={},
        snapshot_id=1,
        data_version=1,
        now=FROZEN_NOW,
        has_team=has_team,
        open_conn=_open,
    )


@pytest.fixture(scope="module")
def world() -> None:
    load_world(os.environ["TEST_DATABASE_URL"])


def _season(ctx: ToolContext) -> ToolResult:
    return get_my_season.handler(ctx, get_my_season.args_model(), None)


@pytest.mark.db
def test_the_season_tool_reads_the_signed_in_users_entry(world: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFpl()
    monkeypatch.setattr(live, "client_factory", lambda settings: fake)
    result = _season(_ctx())
    assert result.ok and result.data is not None
    assert result.data["overall_rank"] == 250_448
    assert len(fake.asked) == 1

    fake.down = True
    failed = _season(_ctx())
    assert failed.error is not None and failed.error.code == "UNAVAILABLE"
    nobody = _season(_ctx(has_team=False))
    assert nobody.error is not None and nobody.error.code == "NO_TEAM_SAVED"


@pytest.mark.db
def test_set_piece_takers_come_back_with_their_club_and_name(world: None) -> None:
    with _open() as conn:
        result = get_insights.handler(_ctx(), get_insights.args_model(view="set_pieces"), conn)
    assert result.data is not None
    city = next(club for club in result.data["clubs"] if club["team"] == "MCI")
    assert city["penalties"][0]["name"] == "Haaland"


@pytest.mark.db
def test_price_pressure_uses_live_counts_once_a_deadline_has_reset_them(
    world: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeFpl()
    monkeypatch.setattr(live, "client_factory", lambda settings: fake)
    args = market.MarketArgs(kind="top_in")
    with _open() as conn:
        conn.execute("update players set updated_at = %s where season_id = %s", [FROZEN_NOW - timedelta(days=9), SEASON])
    market.market_cache.clear()
    fresh = market.get_market_movers.handler(_ctx(), args, None)
    assert fresh.data is not None and fresh.data["top_in"][0]["id"] == CAPTAIN_ID
    market.market_cache.clear()
    fake.down = True
    old = market.get_market_movers.handler(_ctx(), args, None)
    assert old.ok and any("out of date" in note for note in old.notes)
    market.market_cache.clear()


class SlowFpl(FakeFpl):
    """Answers only when told to, and counts how often it was asked."""

    def __init__(self) -> None:
        self.reads: list[int] = []
        self.started = threading.Event()
        self.answer = threading.Event()

    async def bootstrap_static(self, *, retries: int = 3) -> Any:
        self.reads.append(retries)
        self.started.set()
        while not self.answer.is_set():
            await asyncio.sleep(0.01)
        return await super().bootstrap_static()


@pytest.fixture
def slow_fpl(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowFpl]:
    fake = SlowFpl()
    monkeypatch.setattr(live, "client_factory", lambda settings: fake)
    market.market_cache.clear()
    yield fake
    fake.answer.set()
    market.market_cache.clear()


def test_nobody_waits_behind_a_slow_fpl_read(slow_fpl: SlowFpl) -> None:
    first: list[Any] = []
    reader = threading.Thread(target=lambda: first.append(market.market_cache.get()))
    reader.start()
    assert slow_fpl.started.wait(5)
    began = time.monotonic()
    assert [market.market_cache.get() for _ in range(5)] == [None] * 5
    assert time.monotonic() - began < 0.5
    slow_fpl.answer.set()
    reader.join(5)
    assert first[0] is not None and market.market_cache.get() is first[0]
    assert slow_fpl.reads == [1], "one read with one attempt, shared by all"


def test_an_fpl_outage_is_remembered_for_a_minute(slow_fpl: SlowFpl, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(market, "READ_LIMIT_S", 0.05)
    assert [market.market_cache.get() for _ in range(4)] == [None] * 4
    assert len(slow_fpl.reads) == 1
    slow_fpl.answer.set()
    assert market.market_cache.get() is None
    monkeypatch.setattr(market, "RETRY_SECONDS", 0.0)
    assert market.market_cache.get() is not None
    assert len(slow_fpl.reads) == 2


def test_one_attempt_means_one_request() -> None:
    asked: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        raise httpx.ConnectTimeout("slow")

    async def read() -> None:
        async with FplClient(Settings(), transport=httpx.MockTransport(refuse)) as client:
            await client.bootstrap_static(retries=1)

    with pytest.raises(httpx.ConnectTimeout):
        asyncio.run(read())
    assert len(asked) == 1


@pytest.mark.db
def test_season_figures_say_when_a_gameweek_is_missing(world: None) -> None:
    with _open() as conn:
        started = conn.execute(
            "select id, deadline_time from gameweeks where season_id = %s and deadline_time <= %s order by id desc limit 1",
            [SEASON, FROZEN_NOW],
        ).fetchone()
        conn.execute("update fixtures set finished = true where season_id = %s and event = %s", [SEASON, started["id"]])
        assert coverage_note(conn, SEASON, FROZEN_NOW) == []
        conn.execute(
            """
            update fixtures set finished = false
             where id = (select min(id) from fixtures where season_id = %s and event = %s)
            """,
            [SEASON, started["id"]],
        )
        [note] = coverage_note(conn, SEASON, FROZEN_NOW)
        assert f"GW {started['id']}" in note
        conn.rollback()


@pytest.mark.parametrize(("tool", "argument"), [(rank_players, "position"), (market.get_market_movers, "kind")])
def test_the_model_can_leave_an_optional_choice_empty(tool: BoundTool, argument: str) -> None:
    choices = strict_schema(tool.args_model)["properties"][argument]
    assert None in choices["enum"] and len(choices["enum"]) > 1
    assert None not in strict_schema(rank_players.args_model)["properties"]["stat"]["enum"]


def _set_gameweek_finished(finished: bool) -> int:
    with _open() as conn:
        started = conn.execute(
            "select id from gameweeks where season_id = %s and deadline_time <= %s order by id desc limit 1",
            [SEASON, FROZEN_NOW],
        ).fetchone()
        conn.execute(
            "update fixtures set finished = %s where season_id = %s and event = %s", [finished, SEASON, started["id"]]
        )
    return int(started["id"])


def _most_assists(**filters: Any) -> ToolResult:
    market.market_cache.clear()
    return rank_players.handler(_ctx(), rank_players.args_model(stat="assists", **filters), None)


@pytest.mark.db
def test_most_assists_names_everyone_level_in_fpls_live_totals(world: None, monkeypatch: pytest.MonkeyPatch) -> None:
    with _open() as conn:
        rows = conn.execute("select id from players where season_id = %s order by id limit 3", [SEASON]).fetchall()
        first, second, third = (int(row["id"]) for row in rows)
        conn.execute("update players set assists = 0, minutes = 900 where season_id = %s", [SEASON])
        conn.execute("update players set assists = 8 where season_id = %s and id = %s", [SEASON, first])
    fake = FakeFpl()
    fake.totals = {first: {"assists": 8}, second: {"assists": 8}, third: {"assists": 7}}
    monkeypatch.setattr(live, "client_factory", lambda settings: fake)

    gameweek = _set_gameweek_finished(False)
    result = _most_assists(limit=1)
    assert result.data is not None
    assert {row["id"] for row in result.data["players"]} == {first, second}
    assert [row["rank"] for row in result.data["players"]] == [1, 1]
    assert any("Name all 2" in note for note in result.notes)
    assert any(f"GW {gameweek} is not settled" in note for note in result.notes)
    assert [row["rank"] for row in _most_assists(limit=3).data["players"]] == [1, 1, 3]

    fake.down = True
    stored = _most_assists(limit=1)
    assert stored.data is not None and [row["id"] for row in stored.data["players"]] == [first]
    assert any("not all in these figures" in note for note in stored.notes)

    fake.down = False
    _set_gameweek_finished(True)
    settled = _most_assists(limit=1)
    assert settled.data is not None and [row["id"] for row in settled.data["players"]] == [first]
    assert not any("GW" in note for note in settled.notes)
    market.market_cache.clear()


@pytest.mark.db
def test_everyone_gets_stored_rankings_during_an_fpl_outage(
    world: None, slow_fpl: SlowFpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(market, "READ_LIMIT_S", 0.5)
    _set_gameweek_finished(False)
    args = rank_players.args_model(stat="assists")
    results: list[ToolResult] = []
    threads = [
        threading.Thread(target=lambda: results.append(rank_players.handler(_ctx(), args, None))) for _ in range(6)
    ]
    began = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert time.monotonic() - began < 5
    assert len(results) == 6
    for result in results:
        assert result.ok and result.data is not None and result.data["players"]
        assert any("not all in these figures" in note for note in result.notes)
    assert len(slow_fpl.reads) == 1
    _set_gameweek_finished(True)
