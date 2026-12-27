from typing import Any

import pytest
from fastapi import HTTPException

from api.weights_query import parse_weights_query
from fplcore.models import ChipUsed, EntryHistoryRow
from fplcore.player_case import CaseBook
from fplcore.stats.insights import defensive_leaders
from fplcore.stats.market import price_pressure
from fplcore.stats.report import (
    StarterOutlook,
    explain_squad_score,
    score_starting_xi,
    squad_score,
)
from fplcore.stats.season import captain_returns, season_rows, season_summary
from fplcore.stats.squad import captaincy_board, template_threats


def _player(**overrides: object) -> dict:
    base = {
        "id": 1,
        "web_name": "Palmer",
        "team_short": "CHE",
        "position_id": 3,
        "now_cost": 100,
        "selected_by_percent": 10.0,
        "transfers_in_event": 0,
        "transfers_out_event": 0,
        "minutes": 540,
        "starts": 6,
        "goals_scored": 4,
        "assists": 2,
        "expected_goals": 5.0,
        "expected_assists": 1.5,
        "expected_goal_involvements": 6.5,
        "bonus": 8,
        "bps": 180,
        "form": 5.0,
        "recent_minutes": 540,
        "recent_points": 40,
        "recent_xgi": 4.0,
        "recent_dc": 60,
        "dc_hits": 4,
        "dc_starts": 6,
    }
    return {**base, **overrides}


def test_price_pressure_net_over_owners() -> None:
    players = [
        _player(id=1, web_name="In", selected_by_percent=10.0, transfers_in_event=200_000, transfers_out_event=0),
        _player(id=2, web_name="Out", selected_by_percent=10.0, transfers_in_event=0, transfers_out_event=200_000),
    ]
    result = price_pressure(players, total_managers=10_000_000, n=10)
    assert result["likely_to_rise"][0]["id"] == 1
    assert result["likely_to_rise"][0]["pressure"] == 0.2
    assert result["likely_to_fall"][0]["id"] == 2
    assert result["likely_to_fall"][0]["pressure"] == -0.2


def test_defensive_hit_rate() -> None:
    rows = [
        _player(id=10, web_name="A", position_id=2, recent_dc=40, dc_hits=3, dc_starts=5, recent_minutes=450),
        _player(id=11, web_name="B", position_id=3, recent_dc=80, dc_hits=1, dc_starts=5, recent_minutes=450),
    ]
    leaders = defensive_leaders(rows, min_minutes=180, n=10)
    assert leaders[0]["id"] == 10
    assert leaders[0]["hit_rate"] == 0.6
    assert leaders[0]["threshold"] == 10
    assert leaders[1]["threshold"] == 12


def test_captain_returns_includes_triple_captain() -> None:
    history = [EntryHistoryRow(event=1, points=24)]
    picks = {
        1: {
            "picks": [{"element": 10, "is_captain": True, "multiplier": 3}],
            "active_chip": "3xc",
        }
    }
    points = {(10, 1): 8, (11, 1): 6}
    names = {10: "Haaland", 11: "Salah"}
    result = captain_returns(history, picks, points, names, {1: 11})
    assert result["rows"][0]["points"] == 24
    assert result["rows"][0]["multiplier"] == 3
    assert result["rows"][0]["crowd_points"] == 12
    assert result["total"] == 24
    assert result["crowd_total"] == 12


def test_season_summary_best_worst_and_bench() -> None:
    history = [
        EntryHistoryRow(event=1, points=40, total_points=40, points_on_bench=4, event_transfers_cost=0, percentile_rank=40),
        EntryHistoryRow(event=2, points=80, total_points=120, points_on_bench=8, event_transfers_cost=4, percentile_rank=18),
    ]
    gameweeks = {
        1: {"average_entry_score": 50, "highest_score": 100},
        2: {"average_entry_score": 55, "highest_score": 120},
    }
    rows = season_rows(history, gameweeks, [ChipUsed(name="bboost", event=2)])
    summary = season_summary(rows)
    assert summary["best_gw"] == {"event": 2, "points": 80}
    assert summary["worst_gw"] == {"event": 1, "points": 40}
    assert summary["gws_above_average"] == 1
    assert summary["bench_points_total"] == 12
    assert summary["hit_cost_total"] == 4
    assert summary["latest_percentile"] == 18
    assert summary["total_points"] == 120
    assert rows[1]["chip"] == "bboost"
    assert rows[0]["delta_vs_avg"] == -10


def test_template_threats_skips_owned_and_ranks_by_ownership_times_mark() -> None:
    ranked = [
        _player(id=1, web_name="Salah", selected_by_percent=50, tier="great", mark=9.0),
        _player(id=2, web_name="Haaland", selected_by_percent=80, tier="great", mark=8.0),
        _player(id=3, web_name="Punt", selected_by_percent=8, tier="great", mark=9.5),
    ]
    threats = template_threats(ranked, squad_ids={1}, min_ownership=20.0, n=10)
    assert [t["id"] for t in threats] == [2]
    assert threats[0]["threat"] == 640.0


def test_the_captaincy_board_is_in_armband_order_and_keeps_the_score_to_itself() -> None:
    starters = [
        {"id": 1, "mark": 9.0, "tier": "great", "armband": -9.0},
        {"id": 2, "mark": 7.0, "tier": "good", "armband": 5.0},
    ]
    view = captaincy_board(starters, None)
    assert [row["id"] for row in view["board"]] == [2, 1]
    assert all("armband" not in row for row in view["board"])


def _starter(name: str, mark: float, **facts: Any) -> StarterOutlook:
    return StarterOutlook(name=name, mark=mark, **facts)


def test_the_squad_score_is_the_average_mark_and_an_empty_place_counts_as_nothing() -> None:
    assert squad_score([7.0] * 11) == 7.0
    assert squad_score([10.0] * 11) == 10.0
    assert squad_score([10.0] * 10) == 9.1
    assert squad_score([]) == 0.0


def test_a_perfect_side_has_nothing_short_of_10() -> None:
    scored = explain_squad_score([_starter(f"P{i}", 10.0) for i in range(11)])
    assert scored.value == 10.0
    assert scored.notes.short_of_10 == ()
    assert scored.notes.added[:2] == ("P0 is a great pick.", "P1 is a great pick.")


def test_the_notes_say_who_is_strong_who_is_not_and_why() -> None:
    starters = [
        _starter("Haaland", 9.5, strengths=("0.87 expected goals and assists per 90", "7.1 points a game this season")),
        _starter("Palmer", 8.5),
        _starter("Saka", 8.2),
        _starter("Gordon", 0.0, blank=True),
        _starter("Isak", 0.0, unlikely=True),
        _starter("Diop", 2.0, weakness="little goal threat"),
        *[_starter(f"P{i}", 5.0) for i in range(5)],
    ]
    scored = explain_squad_score(starters)
    assert scored.notes.added == (
        "Haaland is a great pick, with 0.87 expected goals and assists per 90 and 7.1 points a game this season.",
        "Palmer is a great pick.",
        "Saka is a great pick too.",
    )
    assert scored.notes.short_of_10 == (
        "Gordon has no game this week, so that place adds nothing.",
        "Isak has a real chance of missing out.",
        "Diop (little goal threat) and P0 hold the score back most.",
        "P1, P2, P3 and P4 are short of a great pick too.",
    )
    assert scored.reason == " ".join([*scored.notes.added, *scored.notes.short_of_10])


def test_a_side_nobody_is_known_in_still_gets_an_answer() -> None:
    scored = score_starting_xi([1, 2], CaseBook.empty())
    assert scored.value == 0.0
    assert scored.notes.short_of_10[0] == "Only 2 of the 11 places are filled."


def test_parse_weights_query_valid() -> None:
    assert parse_weights_query('{"form": 0.4, "xgi": 0.6}') == {"form": 0.4, "xgi": 0.6}


def test_parse_weights_query_rejects_bad_input() -> None:
    for raw in ("{", "[1, 2]", '{"luck": 1}', '{"form": -0.1}', '{"form": "high"}'):
        with pytest.raises(HTTPException) as err:
            parse_weights_query(raw)
        assert err.value.status_code == 422, raw


