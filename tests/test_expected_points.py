"""Expected points follow the FPL scoring rules, fixture by fixture."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from fplcore.metrics.expected_points import (
    DEF,
    FWD,
    GKP,
    MID,
    ExpectedPoints,
    FixtureOutlook,
    MinutesOutlook,
    PlayerRates,
    compute_expected_points,
    fixture_points,
    poisson_floor_div,
)

FULL = MinutesOutlook(start=1.0, sixty=1.0, appear=1.0, minutes=90.0)
AVERAGE = FixtureOutlook(scored=1.5, conceded=1.5, usual_scored=1.5, usual_conceded=1.5)
EASY = FixtureOutlook(scored=3.0, conceded=0.75, usual_scored=1.5, usual_conceded=1.5)


def _rates(position: int, **changes: float) -> PlayerRates:
    base = {"xg": 0.0, "xa": 0.0, "saves": 0.0, "bonus": 0.0, "defensive": 0.0}
    return PlayerRates(position_id=position, **{**base, **changes})


@pytest.mark.parametrize(("position", "points"), [(GKP, 10), (DEF, 6), (MID, 5), (FWD, 4)])
def test_a_goal_is_worth_what_the_position_scores(position: int, points: int) -> None:
    assert fixture_points(_rates(position, xg=0.5), FULL, AVERAGE)["goals"] == pytest.approx(0.5 * points)


@pytest.mark.parametrize(("position", "points"), [(GKP, 4), (DEF, 4), (MID, 1), (FWD, 0)])
def test_a_clean_sheet_needs_sixty_minutes(position: int, points: int) -> None:
    chance = math.exp(-1.5)
    assert fixture_points(_rates(position), FULL, AVERAGE)["clean_sheet"] == pytest.approx(points * chance)
    cameo = MinutesOutlook(start=0.0, sixty=0.0, appear=1.0, minutes=20.0)
    parts = fixture_points(_rates(position), cameo, AVERAGE)
    assert parts["clean_sheet"] == 0
    assert parts["appearance"] == 1


def test_assists_appearance_and_defensive_points() -> None:
    parts = fixture_points(_rates(MID, xa=0.4, defensive=0.5), FULL, AVERAGE)
    assert parts["assists"] == pytest.approx(1.2)
    assert parts["appearance"] == 2
    assert parts["defensive"] == pytest.approx(1.0)


def test_saves_and_goals_conceded_count_in_whole_steps() -> None:
    assert poisson_floor_div(0.0, 3) == 0
    # One point needs three saves, so three expected saves are worth less than one point.
    assert 0.6 < poisson_floor_div(3.0, 3) < 1.0
    keeper = fixture_points(_rates(GKP, saves=3.0), FULL, AVERAGE)
    assert keeper["saves"] == pytest.approx(poisson_floor_div(3.0, 3))
    assert keeper["conceded"] == pytest.approx(-poisson_floor_div(1.5, 2))
    assert fixture_points(_rates(DEF, saves=3.0), FULL, AVERAGE)["saves"] == 0
    assert fixture_points(_rates(MID), FULL, AVERAGE)["conceded"] == 0


def test_a_better_fixture_lifts_attack_and_clean_sheets_and_cuts_saves() -> None:
    forward = _rates(FWD, xg=0.5, bonus=0.5)
    easy, average = fixture_points(forward, FULL, EASY), fixture_points(forward, FULL, AVERAGE)
    assert easy["goals"] == pytest.approx(2 * average["goals"])
    assert easy["bonus"] > average["bonus"]
    keeper = _rates(GKP, saves=3.0)
    easy, average = fixture_points(keeper, FULL, EASY), fixture_points(keeper, FULL, AVERAGE)
    assert easy["clean_sheet"] > average["clean_sheet"]
    assert easy["saves"] < average["saves"]


def _player(player_id: int, position: int, team: int = 1, **changes: object) -> dict[str, object]:
    return {
        "id": player_id, "team_id": team, "position_id": position, "now_cost": 60, "minutes": 540,
        "starts": 6, "expected_goals": 1.5, "expected_assists": 1.0, "assists": 1, "bonus": 3,
        "penalties_order": None, **changes,
    }


def _history(player_id: int, rounds: range, **changes: object) -> list[dict[str, object]]:
    return [
        {
            "player_id": player_id, "round": gw, "opponent_team": 2, "minutes": 90, "starts": 1,
            "expected_goals": 0.25, "expected_assists": 0.17, "bonus": 0, "saves": 0,
            "defensive_contribution": 0, **changes,
        }
        for gw in rounds
    ]


def _fixture(event: int, home: int = 1, away: int = 2, **changes: object) -> dict[str, object]:
    return {
        "event": event, "team_h": home, "team_a": away, "team_h_score": None, "team_a_score": None,
        "finished": False, **changes,
    }


PLAYED = [_fixture(gw, team_h_score=1, team_a_score=1, finished=True) for gw in range(1, 7)]


def _expected(
    players: list[dict[str, object]], history: list[dict[str, object]], upcoming: list[dict[str, object]]
) -> dict[tuple[int, int], ExpectedPoints]:
    return compute_expected_points(
        players=pd.DataFrame(players), history=pd.DataFrame(history),
        fixtures=pd.DataFrame(PLAYED + upcoming), next_gw=7, weeks=3,
    )


def test_a_blank_scores_nothing_and_a_double_counts_both_fixtures() -> None:
    upcoming = [_fixture(7), _fixture(9), _fixture(9)]
    found = _expected([_player(1, MID)], _history(1, range(1, 7)), upcoming)
    single, blank, double = found[1, 7], found[1, 8], found[1, 9]
    assert single.fixture_count == 1
    assert single.total > 2
    assert (blank.fixture_count, blank.total, blank.minutes) == (0, 0, 0)
    assert double.fixture_count == 2
    assert double.total == pytest.approx(2 * single.total)
    assert double.minutes == pytest.approx(2 * single.minutes)


def test_a_double_adds_each_opponent_separately() -> None:
    home, away = _fixture(7), _fixture(8, home=2, away=1)
    both = [_fixture(9), _fixture(9, home=2, away=1)]
    found = _expected([_player(1, FWD)], _history(1, range(1, 7)), [home, away, *both])
    assert found[1, 7].goals > found[1, 8].goals
    assert found[1, 9].total == pytest.approx(found[1, 7].total + found[1, 8].total)


def test_price_does_not_change_expected_points() -> None:
    players = [_player(1, MID, now_cost=45), _player(2, MID, now_cost=150)]
    found = _expected(players, _history(1, range(1, 7)) + _history(2, range(1, 7)), [_fixture(7)])
    assert found[1, 7].total == found[2, 7].total


def test_missing_rows_count_as_not_playing() -> None:
    players = [_player(1, MID), _player(2, MID, minutes=270, starts=3)]
    found = _expected(players, _history(1, range(1, 7)) + _history(2, range(1, 4)), [_fixture(7)])
    assert found[2, 7].minutes < 0.4 * found[1, 7].minutes


def test_a_player_without_minutes_this_season_scores_nothing() -> None:
    unused = _player(1, MID, minutes=0, starts=0, expected_goals=0, expected_assists=0, bonus=0)
    assert _expected([unused], _history(2, range(1, 7)), [_fixture(7)])[1, 7].total == 0


def test_penalty_duty_fades_as_minutes_build() -> None:
    def gain(minutes: int) -> float:
        players = [
            _player(1, FWD, minutes=minutes),
            _player(2, FWD, minutes=minutes, penalties_order=1),
        ]
        found = _expected(players, _history(1, range(1, 7)) + _history(2, range(1, 7)), [_fixture(7)])
        return found[2, 7].goals - found[1, 7].goals

    assert gain(90) > gain(2500) > 0


def test_defensive_points_come_from_reaching_the_threshold() -> None:
    history = _history(1, range(1, 7), defensive_contribution=10) + _history(
        2, range(1, 7), defensive_contribution=9
    )
    found = _expected([_player(1, DEF), _player(2, DEF)], history, [_fixture(7)])
    assert found[1, 7].defensive > found[2, 7].defensive


def test_later_matches_are_not_read() -> None:
    early = _history(1, range(1, 7))
    leaked = early + _history(1, range(7, 9), expected_goals=3.0, starts=0, minutes=1)
    upcoming = [_fixture(7), _fixture(8)]
    assert _expected([_player(1, FWD)], early, upcoming) == _expected([_player(1, FWD)], leaked, upcoming)
