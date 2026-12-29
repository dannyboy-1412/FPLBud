"""The manager's own notes on the chat's answers, 28 December 2026: build the team asked for, and use respected sources."""

import json
import random
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import ENTRY_ID, FROZEN_NOW, SEASON, USER_ID
from psycopg.rows import dict_row

from api.chat.context import used_chip_names
from api.chat.tools import draft as draft_tool
from api.chat.tools import news
from api.chat.tools.draft import _start, draft_full_squad
from api.chat.tools.scout import CARD_NOTE
from api.chat.tools.sources import RESPECTED, is_respected
from fplcore.chat.evidence import asks_for_a_team, decision_kind, missing_lenses, review_message
from fplcore.chat.types import ToolCall, ToolContext, ToolResult
from fplcore.projections import SquadOption
from fplcore.settings import Settings
from fplcore.squad_draft import draft_squad
from fplcore.stats.scouting import club_strengths, evidence_card

# ---------- a team when a team is asked for ----------


@pytest.mark.parametrize(
    "question",
    [
        "give me a full wildcard team with starting 11 and captain",
        "Build me a wildcard team with 100m",
        "can you make a free hit squad for GW20?",
        "wildcard draft please",
        "I need a team for my wildcard",
        "what would your wildcard team be?",
        "pick me a squad from scratch",
        "best WC team",
    ],
)
def test_asking_for_a_team_is_recognised(question: str) -> None:
    assert asks_for_a_team(question)
    assert decision_kind([], question) == "draft"


@pytest.mark.parametrize(
    "question",
    [
        "should I wildcard this week?",
        "when should I play my wildcard?",
        "is my wildcard team any good?",
        "Rate my wildcard draft",
        "should I pick Saka in my wildcard team?",
        "what team has the best fixtures?",
        "show my team",
        "do I need a wildcard for this team?",
    ],
)
def test_other_chip_questions_are_not_taken_as_a_request_for_a_team(question: str) -> None:
    assert not asks_for_a_team(question)


def test_an_answer_without_the_team_is_sent_back() -> None:
    question = "give me a full wildcard team"
    scouted = [(ToolCall(id="a", name="scout_my_squad", arguments={}, raw_arguments="{}"), ToolResult(ok=True, data={}))]
    missing = missing_lenses("draft", scouted)
    assert decision_kind(scouted, question) == "draft" and missing[0] == "whole_team"
    message = review_message("draft", missing)
    assert "draft_full_squad" in message and "never replaces the team" in message
    # The questions that talked the agent out of building it belong to "should I play it?".
    assert "Would transfers do the same job" not in message


def _players(seed: int = 7) -> list[SquadOption]:
    rng = random.Random(seed)
    sizes = {1: 30, 2: 90, 3: 110, 4: 50}
    found, at = [], 1
    for position, count in sizes.items():
        for _ in range(count):
            quality = rng.random()
            found.append(
                SquadOption(
                    id=at, web_name=f"P{at}", team_id=1 + at % 20, position_id=position, cost=40 + int(90 * quality**3),
                    sell=40, in_squad=False, can_in=True, locked=False,
                    proj=tuple(1 + 5 * quality + rng.random() for _ in range(6)), scores_gw1={},
                )
            )
            at += 1
    return found


def test_a_drafted_squad_is_legal_affordable_and_spends_the_money() -> None:
    draft = draft_squad(_players(), budget=1000, weeks=range(1, 6))
    assert draft is not None
    counts = [sum(p.position_id == position for p in draft.players) for position in (1, 2, 3, 4)]
    clubs = [p.team_id for p in draft.players]
    assert counts == [2, 5, 5, 3] and max(clubs.count(club) for club in clubs) <= 3
    assert 960 <= draft.cost == sum(p.cost for p in draft.players) <= 1000
    assert set(draft.lineup.starters) | set(draft.lineup.bench) == {p.id for p in draft.players}


def test_a_drafted_squad_keeps_who_it_must_and_says_when_nothing_fits() -> None:
    players = _players()
    weakest = min(players, key=lambda p: sum(p.proj))
    draft = draft_squad(players, budget=1000, weeks=range(0, 5), keep={weakest.id})
    assert draft is not None and weakest.id in {p.id for p in draft.players}
    assert draft_squad(players, budget=300, weeks=range(0, 5)) is None


def test_the_shortlist_does_not_cost_a_better_squad(monkeypatch: pytest.MonkeyPatch) -> None:
    players = _players(3)

    def worth(limit: int) -> float:
        monkeypatch.setattr("fplcore.squad_draft._RIVALS", limit)
        draft = draft_squad(players, budget=950, weeks=range(0, 1))
        assert draft is not None
        return draft.lineup.rating

    assert worth(12) >= worth(1000) * 0.995


def _snapshot(event: int, chips: list[str]) -> Any:
    return SimpleNamespace(event=event, chips_available=[{"name": name} for name in chips])


def test_a_used_wildcard_is_built_for_the_next_one() -> None:
    assert _start(None, _snapshot(18, ["freehit"]), "wildcard", 19)[0] == 20
    assert _start(None, _snapshot(18, ["wildcard"]), "wildcard", 19) == (19, [])
    assert _start(None, _snapshot(18, ["freehit"]), "free_hit", 19) == (19, [])
    # A squad read in the first half says nothing about the chips of the second.
    assert _start(None, _snapshot(19, []), "wildcard", 20) == (20, [])
    late, notes = _start(None, _snapshot(25, []), "wildcard", 26)
    assert late == 26 and "already played" in notes[0]


def test_a_used_chip_is_named_with_its_gameweek() -> None:
    assert used_chip_names([{"name": "freehit", "event": 10}, "bboost", {"event": 3}]) == ["freehit (GW 10)", "bboost"]
    assert used_chip_names(None) == []


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("fplcore.projections.next_gw_id", lambda *_a, **_k: 9)
    with psycopg.connect(load_world(), row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        yield conn


def _ctx(*, has_team: bool = True) -> ToolContext:
    return ToolContext(
        user_id=USER_ID, entry_id=ENTRY_ID, season_id=SEASON, weights={}, snapshot_id=1, data_version=1,
        now=FROZEN_NOW, has_team=has_team,
    )


def test_the_defence_figures_say_which_part_of_the_season_they_cover() -> None:
    club = club_strengths({1: {"xg_pg": 1.9, "xga_pg": 1.46}}, {1: 44}, {1: 0.94})[1]
    player = {"id": 4, "web_name": "Gabriel", "team_short": "ARS", "position_id": 2, "now_cost": 83, "status": "a"}
    card = evidence_card(player, [], minutes=[], fixtures=[], club=club)
    assert (card["club_xga_pg"], card["club_conceded_pg"], card["club_clean_sheet_pct"]) == (1.46, 0.94, 44)
    assert "last 8 gameweeks only" in CARD_NOTE and "over the whole season" in CARD_NOTE


@pytest.mark.db
def test_a_player_who_is_not_in_the_game_is_reported(world: Any) -> None:
    args = draft_full_squad.args_model.model_validate({"chip": "wildcard", "keep_ids": [999_999]})
    result = draft_full_squad.handler(_ctx(), args, world)
    assert not result.ok and result.error is not None and "999999" in result.error.message


def test_an_injured_favourite_does_not_cost_them_the_team(monkeypatch: pytest.MonkeyPatch) -> None:
    players = _players()
    hurt = replace(players[40], web_name="Saka", proj=(0.0,) * 6)
    options = {p.id: p for p in players} | {hurt.id: hurt}
    case = SimpleNamespace(
        news="Knee injury", weeks=[], club=SimpleNamespace(short="ARS"), lenses=lambda _week: [],
    )
    judged = SimpleNamespace(
        options=options, squad=[], case=lambda _i: case,
        book=SimpleNamespace(data=SimpleNamespace(gameweeks=tuple(range(19, 25)))),
    )
    monkeypatch.setattr(draft_tool, "judge", lambda *_a, **_k: judged)
    monkeypatch.setattr(draft_tool, "lookup_as_of", lambda _conn: None)
    args = draft_full_squad.args_model.model_validate({"chip": "free_hit", "keep_ids": [hurt.id, players[5].id]})
    result = draft_full_squad.handler(_ctx(has_team=False), args, None)
    assert result.ok and result.data is not None
    assert result.data["left_out"] == [{"id": hurt.id, "name": "Saka", "news": "Knee injury"}]
    chosen = {player["id"] for player in result.data["players"]}
    assert len(chosen) == 15 and players[5].id in chosen and hurt.id not in chosen


# ---------- respected sources ----------


def test_only_known_sites_are_respected() -> None:
    assert is_respected("bbc.co.uk") and is_respected("feeds.bbc.co.uk") and is_respected("fantasyfootballscout.co.uk")
    assert not is_respected("fpl-tips-daily.blogspot.com")
    assert not is_respected("notbbc.co.uk") and not is_respected("bbc.co.uk.example.com")
    assert len(RESPECTED) == len(set(RESPECTED)) <= 100  # OpenAI's search takes at most 100.


SCOUT = "https://www.fantasyfootballscout.co.uk/2026/12/20/chips"
BBC = "https://www.bbc.co.uk/sport/football/1"
BLOG = "https://some-random-blog.com/chips"


def _search(
    monkeypatch: pytest.MonkeyPatch, *, cited: list[str | None], listed: list[str], blank: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    """What the search hands back when its citations are cited and the model writes listed as its sources."""
    sent: dict[str, Any] = {}
    digest = {
        "summary": "A double in GW33.",
        "facts": [{"claim": "GW33 will be a double", "source": "a site", "date": "2026-12-20"}],
        "sources": [{"title": "Chips", "site": site, "date": "2026-12-20"} for site in listed],
    }
    if blank:
        digest = {"summary": "", "facts": []}
    notes = [{"type": "url_citation", "url_citation": {"url": url, "title": "Page"}} for url in cited]

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        message = {"content": json.dumps(digest), "annotations": notes}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    monkeypatch.setattr(
        news, "client_factory",
        lambda settings: httpx.Client(base_url="https://x/", transport=httpx.MockTransport(handler)),
    )
    return news.search("free hit timing", Settings(chat_llm_api_key="k"), today="2026-12-28"), sent


def test_a_digest_that_cites_only_respected_sites_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    found, sent = _search(monkeypatch, cited=[SCOUT, BBC, SCOUT], listed=["arsenal.com", "bbc.co.uk"])
    assert sent["tools"][0]["parameters"]["allowed_domains"] == list(RESPECTED)
    assert sent["tools"][0]["parameters"]["engine"] == "exa", "the default engine sends no citations"
    assert found["facts"] and found["reported_gameweeks"] == [{"gw": 33}]
    assert found["sources"] == [
        {"title": "Page", "site": "fantasyfootballscout.co.uk"},
        {"title": "Page", "site": "bbc.co.uk"},
    ], "each cited page once, and nothing the model lists"


@pytest.mark.parametrize("cited", [[], [BLOG]])
def test_a_blank_reply_stays_blank_so_it_is_not_shared(monkeypatch: pytest.MonkeyPatch, cited: list[str | None]) -> None:
    found, _ = _search(monkeypatch, cited=cited, listed=[], blank=True)
    assert found["summary"] == "" and found["facts"] == [] and found["sources"] == []


@pytest.mark.parametrize(
    ("cited", "listed"),
    [
        pytest.param([], [], id="no source or citation"),
        pytest.param([], ["bbc.co.uk"], id="a source the search did not cite"),
        pytest.param([BLOG], ["some-random-blog.com"], id="only a blog"),
        pytest.param([BBC, BLOG], ["bbc.co.uk"], id="a blog beside a respected site"),
        pytest.param([BLOG], ["bbc.co.uk"], id="a blog passed off as the BBC"),
        pytest.param([BBC, None], ["bbc.co.uk"], id="a citation with no address"),
        pytest.param([BBC, "https://bbc.co.uk@some-random-blog.com/"], [], id="an address dressed up as the BBC"),
        pytest.param([BBC, "https://[bbc.co.uk/"], [], id="a broken address"),
    ],
)
def test_a_digest_that_may_rest_on_an_unknown_site_is_dropped(
    monkeypatch: pytest.MonkeyPatch, cited: list[str | None], listed: list[str]
) -> None:
    found, _ = _search(monkeypatch, cited=cited, listed=listed)
    assert found["facts"] == [] and found["sources"] == [] and "GW33" not in found["summary"]
    assert found["reported_gameweeks"] == []
