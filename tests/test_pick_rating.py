"""A pick rating follows what a manager weighs up, and a tier follows the rating."""

from __future__ import annotations

from dataclasses import replace

import pandas as pd
import pytest

from fplcore.metrics.pick_rating import (
    DEF,
    FWD,
    GKP,
    MID,
    MatchView,
    MinutesOutlook,
    PickRating,
    PlayerRates,
    compute_pick_ratings,
    haul_chance,
    mark,
    rate_week,
    tier,
)

FULL = MinutesOutlook(start=1.0, sixty=1.0, appear=1.0, minutes=90.0)
AVERAGE = MatchView(
    at_home=True, fdr=3, attack=1.4, defence=1.4, opponent_attack=1.4, opponent_defence=1.4, league=1.4
)
STRONG = replace(AVERAGE, opponent_attack=2.1, opponent_defence=0.9, fdr=5)
KIND = replace(AVERAGE, opponent_attack=1.0, opponent_defence=2.0, fdr=2)


def _rates(position: int, **changes: float) -> PlayerRates:
    base = {"xg": 0.2, "xa": 0.1, "defensive": 0.2, "record": 3.5}
    return PlayerRates(position_id=position, **{**base, **changes})


def _rating(rates: PlayerRates, match: MatchView = AVERAGE, outlook: MinutesOutlook = FULL) -> float:
    return rate_week(1, 1, rates, outlook, [match]).total


@pytest.mark.parametrize("position", [GKP, DEF, MID, FWD])
def test_a_kinder_opponent_always_helps(position: int) -> None:
    kind, average, hard = (_rating(_rates(position), match) for match in (KIND, AVERAGE, STRONG))
    assert kind > average > hard


def test_a_goalkeeper_is_not_rewarded_for_facing_a_strong_attack() -> None:
    """More saves do not make up for the goals. This once put a keeper at Liverpool above one hosting Sunderland."""
    assert _rating(_rates(GKP), KIND) > _rating(_rates(GKP), STRONG) + 0.5


def test_more_chances_a_better_record_and_defensive_work_all_count() -> None:
    plain = _rating(_rates(MID))
    assert _rating(_rates(MID, xg=0.5)) > plain
    assert _rating(_rates(MID, record=6.0)) > plain
    assert _rating(_rates(MID, defensive=0.6)) == pytest.approx(plain + 0.8)


def test_a_solid_club_lifts_a_defender_and_does_nothing_for_a_forward() -> None:
    solid = replace(AVERAGE, defence=1.0)
    assert _rating(_rates(DEF), solid) > _rating(_rates(DEF))
    assert _rating(_rates(FWD), solid) == _rating(_rates(FWD))


def test_a_rating_falls_with_the_chance_of_starting() -> None:
    half = MinutesOutlook(start=0.5, sixty=0.5, appear=0.7, minutes=50.0)
    assert 0.4 * _rating(_rates(MID)) < _rating(_rates(MID), outlook=half) < 0.7 * _rating(_rates(MID))


def test_big_scores_come_from_attackers_with_chances() -> None:
    assert haul_chance(_rates(FWD, xg=0.8), KIND) > haul_chance(_rates(FWD, xg=0.3), KIND)
    assert haul_chance(_rates(FWD, xg=0.8), KIND) > haul_chance(_rates(FWD, xg=0.8), STRONG)
    assert haul_chance(_rates(GKP), KIND) < 0.05


def test_marks_and_tiers_rise_together_and_keepers_have_their_own_scale() -> None:
    ratings = [0.0, 1.0, 2.5, 3.5, 4.3, 5.0, 6.5, 12.0]
    marks = [mark(MID, rating) for rating in ratings]
    assert marks == sorted(marks) and marks[0] == 0.0 and marks[-1] == 10.0
    assert [tier(value) for value in (3.9, 4.0, 6.0, 8.0)] == ["weak", "fair", "good", "great"]
    assert tier(mark(GKP, 3.8)) == "great" and tier(mark(MID, 3.8)) == "fair"


def _player(player_id: int, position: int, team: int = 1, **changes: object) -> dict[str, object]:
    return {
        "id": player_id, "team_id": team, "position_id": position, "now_cost": 60, "minutes": 540,
        "starts": 6, "expected_goals": 1.5, "expected_assists": 1.0, "assists": 1,
        "penalties_order": None, "points_per_game": 4.0, "total_points": 24, **changes,
    }


def _history(player_id: int, rounds: range, **changes: object) -> list[dict[str, object]]:
    return [
        {
            "player_id": player_id, "round": gw, "opponent_team": 2, "minutes": 90, "starts": 1,
            "expected_goals": 0.25, "expected_assists": 0.17,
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


def _ratings(
    players: list[dict[str, object]], history: list[dict[str, object]], upcoming: list[dict[str, object]]
) -> dict[tuple[int, int], PickRating]:
    return compute_pick_ratings(
        players=pd.DataFrame(players), history=pd.DataFrame(history),
        fixtures=pd.DataFrame(PLAYED + upcoming), next_gw=7, weeks=3,
    )


def test_a_blank_is_worth_nothing_and_a_double_counts_both_matches() -> None:
    upcoming = [_fixture(7), _fixture(9), _fixture(9)]
    found = _ratings([_player(1, MID)], _history(1, range(1, 7)), upcoming)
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
    found = _ratings([_player(1, FWD)], _history(1, range(1, 7)), [home, away, *both])
    assert found[1, 7].total > found[1, 8].total
    assert found[1, 9].total == pytest.approx(found[1, 7].total + found[1, 8].total)


def test_price_does_not_change_a_rating() -> None:
    players = [_player(1, MID, now_cost=45), _player(2, MID, now_cost=150)]
    found = _ratings(players, _history(1, range(1, 7)) + _history(2, range(1, 7)), [_fixture(7)])
    assert found[1, 7].total == found[2, 7].total


def test_missing_rows_count_as_not_playing() -> None:
    players = [_player(1, MID), _player(2, MID, minutes=270, starts=3)]
    found = _ratings(players, _history(1, range(1, 7)) + _history(2, range(1, 4)), [_fixture(7)])
    assert found[2, 7].minutes < 0.4 * found[1, 7].minutes


def test_a_player_without_minutes_this_season_is_worth_nothing() -> None:
    unused = _player(1, MID, minutes=0, starts=0, expected_goals=0, expected_assists=0)
    assert _ratings([unused], _history(2, range(1, 7)), [_fixture(7)])[1, 7].total == 0


def test_penalty_duty_fades_as_minutes_build() -> None:
    def gain(minutes: int) -> float:
        players = [
            _player(1, FWD, minutes=minutes),
            _player(2, FWD, minutes=minutes, penalties_order=1),
        ]
        found = _ratings(players, _history(1, range(1, 7)) + _history(2, range(1, 7)), [_fixture(7)])
        return found[2, 7].sources["chances"] - found[1, 7].sources["chances"]

    assert gain(90) > gain(2500) > 0


def test_defensive_points_come_from_reaching_the_threshold() -> None:
    history = _history(1, range(1, 7), defensive_contribution=10) + _history(
        2, range(1, 7), defensive_contribution=9
    )
    found = _ratings([_player(1, DEF), _player(2, DEF)], history, [_fixture(7)])
    assert found[1, 7].sources["work"] > found[2, 7].sources["work"]


def test_later_matches_are_not_read() -> None:
    early = _history(1, range(1, 7))
    leaked = early + _history(1, range(7, 9), expected_goals=3.0, starts=0, minutes=1)
    upcoming = [_fixture(7), _fixture(8)]
    assert _ratings([_player(1, FWD)], early, upcoming) == _ratings([_player(1, FWD)], leaked, upcoming)


def test_one_big_week_barely_moves_a_season_record() -> None:
    steady = _player(1, FWD, points_per_game=4.0, total_points=60)
    haul = _player(2, FWD, points_per_game=5.1, total_points=77)
    found = _ratings([steady, haul], _history(1, range(1, 7)) + _history(2, range(1, 7)), [_fixture(7)])
    assert 0 < found[2, 7].total - found[1, 7].total < 0.4
