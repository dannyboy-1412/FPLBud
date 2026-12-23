from datetime import date
from decimal import Decimal

import pandas as pd

from fplcore.metrics.combine import (
    appear_odds,
    availability,
    playing_share,
    projected_points,
    return_date,
)
from fplcore.metrics.compute import (
    compute_minutes_raw,
    compute_player_metrics,
    fixture_features_for_gw,
    team_form_ratings,
)


def test_availability_and_projection() -> None:
    assert availability(chance_of_playing_next_round=50, status="d", k=1) == 0.5
    assert availability(chance_of_playing_next_round=None, status="a", k=1) == 1.0
    assert availability(chance_of_playing_next_round=None, status="u", k=1) == 0.0
    assert projected_points(expected_points=6.0, avail=0.5) == 3.0
    assert playing_share(90.0, 2) == 0.5
    assert playing_share(0.0, 1) == 0.0
    assert playing_share(0.0, 0) == 0.0


def _out(status: str, news: str, k: int, kickoff: date) -> float:
    return availability(chance_of_playing_next_round=0, status=status, k=k, news=news, kickoff=kickoff)


def test_a_ruled_out_player_misses_every_match_before_the_return_date() -> None:
    news = "Thigh injury - Expected back 27 Dec"
    assert _out("i", news, 1, date(2026, 12, 28)) == 0.0
    assert _out("i", news, 2, date(2026, 12, 26)) == 0.0
    assert _out("i", news, 2, date(2026, 12, 30)) == 0.7
    assert _out("i", news, 3, date(2027, 1, 20)) == 0.9
    assert _out("s", "Suspended until 29 Dec", 2, date(2026, 12, 30)) == 1.0


def test_an_injury_with_no_date_is_a_long_shot_for_next_week() -> None:
    chances = [_out("i", "Knee injury - Unknown return date", k, date(2026, 12, 30)) for k in range(1, 5)]
    assert chances == [0.0, 0.15, 0.25, 0.35]
    # A doubt is short term, so it fades by half each week.
    assert availability(chance_of_playing_next_round=50, status="d", k=2) == 0.75


def test_return_dates_take_the_closest_year() -> None:
    assert return_date("Knee injury - Expected back 02 Jan", date(2026, 12, 28)) == date(2027, 1, 2)
    assert return_date("Suspended until 29 Dec", date(2027, 1, 3)) == date(2026, 12, 29)
    assert return_date("Knock - 75% chance of playing", date(2026, 12, 28)) is None
    assert return_date("Expected back 31 Feb", date(2026, 12, 28)) is None


def test_appear_odds_rise_with_expected_minutes() -> None:
    assert appear_odds(0.0, 1.0) == 0.0
    assert appear_odds(0.96, 1.0) == 0.97
    assert appear_odds(1.0, 0.5) == 0.49
    odds = [appear_odds(share / 20, 1.0) for share in range(21)]
    assert odds == sorted(odds)


def test_compute_metrics_smoke() -> None:
    players = pd.DataFrame(
        [
            {
                "id": 1,
                "team_id": 1,
                "position_id": 4,
                "form": 8.0,
                "points_per_game": 8.0,
                "now_cost": 140,
                "minutes": 540,
                "starts": 6,
                "status": "a",
                "chance_of_playing_next_round": 100,
                "transfers_in_event": 1000,
                "transfers_out_event": 100,
                "expected_goals_per_90": 0.6,
                "expected_assists_per_90": 0.2,
                "expected_goals_conceded_per_90": 1.0,
            },
            {
                "id": 2,
                "team_id": 2,
                "position_id": 4,
                "form": 2.0,
                "points_per_game": 2.0,
                "now_cost": 55,
                "minutes": 90,
                "starts": 1,
                "status": "a",
                "chance_of_playing_next_round": None,
                "transfers_in_event": 10,
                "transfers_out_event": 200,
                "expected_goals_per_90": 0.1,
                "expected_assists_per_90": 0.05,
                "expected_goals_conceded_per_90": 1.4,
            },
            {
                "id": 3,
                "team_id": 1,
                "position_id": 1,
                "form": 0.0,
                "points_per_game": 0.0,
                "now_cost": 45,
                "minutes": 0,
                "starts": 0,
                "status": "a",
                "chance_of_playing_next_round": None,
                "transfers_in_event": 0,
                "transfers_out_event": 0,
                "expected_goals_per_90": 0.0,
                "expected_assists_per_90": 0.0,
                "expected_goals_conceded_per_90": 1.2,
            },
        ]
    )
    history = pd.DataFrame(
        [
            {
                "player_id": 1,
                "round": r,
                "minutes": 90,
                "starts": 1,
                "total_points": 8,
                "expected_goals": 0.5,
                "expected_assists": 0.2,
                "expected_goals_conceded": 1.0,
            }
            for r in range(1, 6)
        ]
        + [
            {
                "player_id": 2,
                "round": r,
                "minutes": 20,
                "starts": 0,
                "total_points": 1,
                "expected_goals": 0.0,
                "expected_assists": 0.0,
                "expected_goals_conceded": 1.0,
            }
            for r in range(1, 6)
        ]
    )
    for column in ("expected_goals", "expected_assists", "expected_goals_conceded"):
        history[column] = history[column].map(Decimal)
    fixtures = pd.DataFrame(
        [
            {
                "id": 1,
                "event": 7,
                "team_h": 1,
                "team_a": 2,
                "team_h_difficulty": 2,
                "team_a_difficulty": 4,
                "finished": False,
            }
        ]
        + [
            {
                "id": 1 + gw,
                "event": gw,
                "team_h": 1,
                "team_a": 2,
                "team_h_difficulty": 2,
                "team_a_difficulty": 4,
                "finished": True,
            }
            for gw in range(1, 7)
        ]
    )
    rows = compute_player_metrics(
        players=players,
        history=history,
        fixtures=fixtures,
        snapshots=pd.DataFrame(),
        next_gw=7,
        last_rounds=[2, 3, 4, 5, 6],
        total_players=10_000_000,
        hours_since_deadline=24,
    )
    gw7 = [r for r in rows if r.computed_for_gw == 7]
    assert len(gw7) == 3
    haaland = next(r for r in gw7 if r.player_id == 1)
    assert haaland.fixture_count == 1
    assert haaland.fixture_score == 0.75
    assert haaland.home_score == 1.0
    assert haaland.form_score >= 0.5
    assert haaland.expected_points > 0
    assert all(r.expected_points == 0 for r in rows if r.computed_for_gw > 7)
    keeper = next(r for r in gw7 if r.player_id == 3)
    assert keeper.expected_points == 0.0
    assert keeper.xgi_raw > 0


def _player(player_id: int, team_id: int, position_id: int) -> dict:
    return {
        "id": player_id,
        "team_id": team_id,
        "position_id": position_id,
        "form": 1.0,
        "points_per_game": 2.0,
        "now_cost": 50,
        "minutes": 400,
        "starts": 4,
        "status": "a",
        "chance_of_playing_next_round": 100,
        "transfers_in_event": 0,
        "transfers_out_event": 0,
        "expected_goals_per_90": 0.1,
        "expected_assists_per_90": 0.05,
        "expected_goals_conceded_per_90": 1.0,
    }


def _appearances(player_id: int, starts: list[int], minutes: list[int]) -> list[dict]:
    rows = []
    for rnd, started, played in zip(range(1, len(starts) + 1), starts, minutes, strict=True):
        rows.append(
            {
                "player_id": player_id,
                "round": rnd,
                "minutes": played,
                "starts": started,
                "total_points": 2,
                "expected_goals": 0.1,
                "expected_assists": 0.0,
                "expected_goals_conceded": 0.5,
            }
        )
    return rows


def test_recent_starts_count_more_than_a_flat_average() -> None:
    players = pd.DataFrame([_player(1, 1, 3)])
    history = pd.DataFrame(_appearances(1, [0, 0, 1, 1, 1, 1], [0, 0, 90, 90, 90, 90]))
    score = float(compute_minutes_raw(players, history).iloc[0])
    assert score >= 0.85
    assert score > 4 / 6


def test_a_seventy_minute_starter_keeps_most_of_his_projection() -> None:
    players = pd.DataFrame([_player(1, 1, 3)])
    history = pd.DataFrame(_appearances(1, [1, 1, 1, 1, 1, 1], [70, 70, 70, 70, 70, 70]))
    score = float(compute_minutes_raw(players, history).iloc[0])
    assert 0.84 <= score <= 0.87


def test_fixture_ease_stays_on_fdr_without_finished_matches() -> None:
    players = pd.DataFrame([_player(1, 1, 3)])
    fixtures = pd.DataFrame(
        [{"id": 1, "event": 10, "team_h": 1, "team_a": 2, "team_h_difficulty": 2, "team_a_difficulty": 4}]
    )
    ease, home, counts = fixture_features_for_gw(players, fixtures, 10)
    assert float(ease.iloc[0]) == 0.75
    assert float(home.iloc[0]) == 1.0
    assert int(counts.iloc[0]) == 1


def test_a_leaky_opponent_raises_attacker_ease_above_the_fdr() -> None:
    players = pd.DataFrame([_player(1, 1, 3), _player(2, 2, 2)])
    upcoming = pd.DataFrame(
        [{"id": 9, "event": 10, "team_h": 2, "team_a": 1, "team_h_difficulty": 2, "team_a_difficulty": 4}]
    )
    history_rows = []
    for rnd in range(1, 7):
        history_rows.append(
            {
                "player_id": 11,
                "round": rnd,
                "opponent_team": 2,
                "expected_goals": 2.0,
                "team_id": 1,
            }
        )
        history_rows.append(
            {
                "player_id": 22,
                "round": rnd,
                "opponent_team": 1,
                "expected_goals": 0.2,
                "team_id": 2,
            }
        )
    ratings = team_form_ratings(pd.DataFrame(history_rows), pd.DataFrame(), players)
    ease, _, _ = fixture_features_for_gw(players, upcoming, 10, ratings)
    attacker = float(ease.iloc[0])
    assert attacker > 0.25

    defender_ease, _, _ = fixture_features_for_gw(players, upcoming, 10, ratings)
    assert float(defender_ease.iloc[1]) < 0.75


