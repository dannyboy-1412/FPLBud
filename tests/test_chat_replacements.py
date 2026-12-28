"""Asked for a replacement, chat names players to buy: team-mates first, then regulars from other clubs."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from api.chat.tools import scout
from api.chat.tools.scout import ScoutBoard, TargetArgs, scout_targets
from fplcore.chat.evidence import (
    asks_for_a_replacement,
    decision_kind,
    missing_lenses,
    review_message,
)
from fplcore.chat.types import ToolCall, ToolResult
from fplcore.stats.scouting import blanks_running, plays_regularly, price_standing

ROUNDS = [17, 16, 15, 14, 13, 12]
ARS, LEE, BOU = 1, 2, 3
GABRIEL, WHITE, SALIBA, KONSA, BOGLE, HILL, ROTATED, DOUBT, DEAR = 4, 10, 6, 31, 330, 60, 70, 71, 72


@pytest.mark.parametrize(
    "question",
    [
        "Help me find a good replacement for gabriel",
        "who should replace Gabriel?",
        "Gabriel replacement?",
        "any alternatives to Gabriel?",
        "Is there a good replacement for Gabriel?",
        "who can I get instead of Gabriel",
        "swap Gabriel for who?",
        "how do I replace Gabriel?",
        "I want to replace Gabriel with someone cheaper",
        "who should I swap Gabriel for?",
        "Gabriel has blanked 3 times. Who should I replace him with?",
        "If I sell Gabriel, who should replace him?",
        "I need a replacement for Gabriel without taking a hit",
        "do analysis on morgan rogers and suggest replacements incase he blanks next week",
    ],
)
def test_asking_who_could_come_in_is_recognised(question: str) -> None:
    assert asks_for_a_replacement(question)
    assert decision_kind([], question, names_player=True) == "replacement"


@pytest.mark.parametrize(
    "question",
    [
        "should I sell Gabriel?",
        "should I replace Gabriel?",
        "is Bogle a good replacement for Gabriel?",
        "Suggest transfers",
        "swap Gabriel for Bogle?",
        "do I need a replacement for Gabriel?",
        "Gabriel or Bogle?",
        "Hi, should I sell Gabriel for someone cheaper?",
        "Gabriel has blanked 3 times, should I sell him for another defender?",
        "I have 2 free transfers. Should I replace Gabriel with someone else?",
        "Can I sell Gabriel for someone better or keep him?",
        "Hey, is Bogle a good replacement for Gabriel?",
        "Who should I start instead of Saka this week?",
        "who should I bench instead of Saka?",
        "Who should I TC instead of Haaland?",
        "who should I give the band to instead of Haaland",
        "rate my team, any alternatives?",
        "Any alternative to taking a hit?",
        "Who replaces Saka on penalties?",
        "Do you recommend I sell Gabriel for someone cheaper?",
        "Would it be smart to sell Gabriel for someone cheaper?",
        "Sell Gabriel for someone else or not?",
        "Please tell me if I should sell Gabriel for someone cheaper",
        "Rate my team and suggest replacements for Gabriel",
        "Who should I pick instead of Haaland as skipper?",
        "Who came on instead of Saka?",
        "Who is taking corners instead of Saka?",
        "Who will replace Saka in the Arsenal lineup while he is injured?",
        "I want to replace Gabriel with Bogle",
        "any alternatives to Haaland for captain?",
        "is there an alternative to my wildcard?",
    ],
)
def test_whether_to_sell_is_a_different_question(question: str) -> None:
    assert not asks_for_a_replacement(question)


@pytest.mark.parametrize(
    "question",
    ["Who should I replace this week?", "I need replacements for my injured players", "suggest replacements"],
)
def test_with_nobody_named_it_is_still_a_question_about_the_squad(question: str) -> None:
    assert decision_kind([], question) != "replacement"
    assert decision_kind([], "find me a replacement for him") == "replacement"


def test_the_review_asks_for_options_and_not_for_a_reason_to_keep_him() -> None:
    question = "Help me find a good replacement for gabriel"
    squad = [(ToolCall(id="a", name="scout_my_squad", arguments={}, raw_arguments="{}"), ToolResult(ok=True, data={}))]
    missing = missing_lenses("replacement", squad)
    assert decision_kind(squad, question, names_player=True) == "replacement" and missing == ["options", "news"]
    message = review_message("replacement", missing, free_transfers=4)
    assert "replacing_id" in message and "never the opening line" in message
    # These talked the agent out of answering. They belong to "should I sell him?".
    assert "How many transfers do you keep" not in message
    assert "Are you selling a good player" not in message


def test_three_blanks_in_a_row_are_counted_and_missed_matches_are_not() -> None:
    def rows(*points: int, missed: int | None = None) -> list[dict[str, Any]]:
        return [{"minutes": 0 if at == missed else 90, "total_points": value} for at, value in enumerate(points)]

    assert blanks_running(rows(2, 3, 2, 10, 2)) == 3
    assert blanks_running(rows(0, 2, 6, missed=0)) == 1
    assert blanks_running([]) == 0


def test_two_full_matches_do_not_hide_four_short_ones() -> None:
    assert plays_regularly([90, 90, 90, 90, 0, 90])
    assert plays_regularly([80, 86, 90, 67, 0, 0])
    # Hincapie and White in December 2026. Hincapie averaged 51 minutes.
    assert not plays_regularly([34, 90, 19, 29, 90, 45])
    assert not plays_regularly([55, 74, 90, 0, 60, 0])
    assert not plays_regularly([])


def test_the_gap_to_the_next_price_is_given_only_for_the_dearest() -> None:
    players = [{"id": at, "position_id": 2, "now_cost": cost} for at, cost in enumerate((84, 65, 60))]
    players.append({"id": 9, "position_id": 4, "now_cost": 150})
    assert price_standing(players[0], players) == {"price_rank_in_position": 1, "dearer_than_next_by_m": 1.9}
    assert price_standing(players[1], players) == {"price_rank_in_position": 2}


def _row(player_id: int, name: str, team: int, cost: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": player_id, "web_name": name, "team_short": {ARS: "ARS", LEE: "LEE", BOU: "BOU"}[team], "team_id": team,
        "position_id": 2, "now_cost": cost, "selected_by_percent": 10, "minutes": 1200, "starts": 14,
        "total_points": 70, "points_per_game": 4, "form": 3, "goals_scored": 1, "assists": 1, "expected_goals": 1.0,
        "expected_assists": 1.0, "status": "a", "chance_of_playing_next_round": None, **extra,
    }


# Minutes in the last six gameweeks, newest first. No Arsenal defender but Gabriel plays every week.
EVERY_WEEK = [90] * 6
MINUTES = {
    GABRIEL: EVERY_WEEK, WHITE: [55, 74, 90, 0, 60, 0], SALIBA: [90, 0, 90, 0, 90, 0], KONSA: [0, 90, 0, 90, 0, 0],
    BOGLE: [90, 90, 90, 90, 0, 90], HILL: EVERY_WEEK, ROTATED: [90, 90, 19, 29, 45, 34], DOUBT: EVERY_WEEK, DEAR: EVERY_WEEK,
}


@pytest.fixture
def market(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    rows = [
        _row(GABRIEL, "Gabriel", ARS, 84),
        _row(WHITE, "White", ARS, 52),
        _row(SALIBA, "Saliba", ARS, 59),
        _row(KONSA, "Konsa", ARS, 45),
        _row(BOGLE, "Bogle", LEE, 49, points_per_game=5.3),
        _row(HILL, "Hill", BOU, 60, points_per_game=5.1),
        _row(ROTATED, "Rotated", LEE, 45, points_per_game=9),
        _row(DOUBT, "Doubt", LEE, 50, status="d", chance_of_playing_next_round=25),
        _row(DEAR, "Dear", BOU, 100),
        _row(900, "ArsenalMid", ARS, 100, position_id=3),
        _row(901, "ArsenalForward", ARS, 80, position_id=4),
    ]
    state: dict[str, Any] = {"owned": [GABRIEL, 900, 901]}
    board = ScoutBoard(
        season="2026/27", gws=[18, 19, 20, 21], players={row["id"]: row for row in rows}, fixtures=[], clubs={},
        rounds=ROUNDS, club_rounds={team: set(ROUNDS) for team in (ARS, LEE, BOU)},
    )

    def snapshot(*_args: Any) -> Any:
        picks = [{"element": player_id} for player_id in state["owned"]]
        return SimpleNamespace(picks=picks, bank=5, selling_prices={str(GABRIEL): 82})

    def matches(_conn: Any, _season: str, ids: list[int], _rounds: list[int]) -> dict[int, list[dict[str, Any]]]:
        points = [2, 3, 2, 10, 2, 1]
        return {
            player_id: [
                {"round": gw, "minutes": played, "starts": 1, "total_points": scored}
                for gw, played, scored in zip(ROUNDS, MINUTES[player_id], points, strict=True)
            ]
            for player_id in ids
        }

    monkeypatch.setattr(scout, "load_board", lambda *_: board)
    monkeypatch.setattr(scout, "user_snapshot", snapshot)
    monkeypatch.setattr(scout, "player_window_totals", lambda *_: {key: {"minutes": sum(value)} for key, value in MINUTES.items()})
    monkeypatch.setattr(scout, "recent_match_rows", matches)
    monkeypatch.setattr(scout, "season_hauls", lambda *_: {})
    monkeypatch.setattr(scout, "lookup_as_of", lambda *_: None)
    return state


def _replace(**args: Any) -> dict[str, Any]:
    ctx: Any = SimpleNamespace(season_id="2026/27", data_version=1)
    result = scout_targets.handler(ctx, TargetArgs(position="DEF", replacing_id=GABRIEL, **args), None)
    assert result.ok, result.error
    return result.data


def test_replacing_gabriel_shows_his_price_his_blanks_his_team_mates_and_regulars(market: dict[str, Any]) -> None:
    data = _replace()
    gabriel = data["replacing"]
    assert gabriel["blanks_running"] == 3 and gabriel["price_rank_in_position"] == 2
    assert gabriel["sell_m"] == 8.2 and data["budget_m"] == 8.7
    # He makes three from Arsenal, and selling him frees the place.
    assert [card["name"] for card in data["same_club"]] == ["White", "Saliba", "Konsa"]
    assert not any(card["plays_regularly"] for card in data["same_club"])
    assert data["same_club"][0]["frees_m"] == 3.0
    # Rotated, doubtful and unaffordable players are left out, whatever their points per game.
    assert [card["name"] for card in data["players"]] == ["Hill", "Bogle"]
    assert all(card["plays_regularly"] for card in data["players"])


def test_a_regular_team_mate_is_listed_once_and_a_full_club_is_left_out(
    market: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(MINUTES, WHITE, EVERY_WEEK)
    data = _replace()
    assert data["same_club"][0]["name"] == "White" and data["same_club"][0]["plays_regularly"]
    assert "leads_on" in data["same_club"][0]
    assert "White" not in [card["name"] for card in data["players"]]
    market["owned"] = [GABRIEL, 900, 901, KONSA]
    assert _replace()["same_club"] == []


def test_with_no_regulars_the_best_of_the_rest_are_listed_as_risks(
    market: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for player_id in (BOGLE, HILL):
        monkeypatch.setitem(MINUTES, player_id, [90, 0, 0, 90, 0, 20])
    players = _replace()["players"]
    assert {"Bogle", "Hill"} <= {card["name"] for card in players}
    assert not any(card["plays_regularly"] for card in players)


def test_a_lower_price_limit_still_applies(market: dict[str, Any]) -> None:
    data = _replace(max_price_m=5.0)
    assert data["budget_m"] == 5.0
    assert [card["name"] for card in data["players"]] == ["Bogle"]


def test_an_unknown_player_to_replace_is_an_error(market: dict[str, Any]) -> None:
    ctx: Any = SimpleNamespace(season_id="2026/27", data_version=1)
    result = scout_targets.handler(ctx, TargetArgs(position="DEF", replacing_id=12345), None)
    assert not result.ok and result.error is not None and result.error.code == "NOT_FOUND"
