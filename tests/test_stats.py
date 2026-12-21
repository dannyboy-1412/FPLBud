import pytest
from fastapi import HTTPException

from api.weights_query import parse_weights_query
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.models import ChipUsed, EntryHistoryRow
from fplcore.projections import GameweekProjection, PlayerProjection
from fplcore.stats.insights import defensive_leaders
from fplcore.stats.market import price_pressure
from fplcore.stats.report import (
    StarterOutlook,
    explain_squad_score,
    score_starting_xi,
    squad_projected_points,
    squad_score_for_xi,
    xi_expected_points,
)
from fplcore.stats.season import captain_returns, season_rows, season_summary
from fplcore.stats.squad import template_threats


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


def test_template_threats_skips_owned_and_ranks_by_ownership_times_proj() -> None:
    ranked = [
        _player(id=1, web_name="Salah", selected_by_percent=50, proj=20),
        _player(id=2, web_name="Haaland", selected_by_percent=80, proj=18),
        _player(id=3, web_name="Punt", selected_by_percent=8, proj=22),
    ]
    threats = template_threats(ranked, squad_ids={1}, min_ownership=20.0, n=10)
    assert [t["id"] for t in threats] == [2]
    assert threats[0]["threat"] == 1440.0


def _spread_field() -> list[float]:
    return [1.0, 2.0, 3.0, 4.0]


def test_squad_score_averages_each_starter_once() -> None:
    field = _spread_field()
    # 2.5 sits between the 25th (1.75) and the 98th (3.94), so each starter is 3.4.
    assert squad_score_for_xi([2.5] * 11, field) == 3.4


def test_squad_score_premium_xi_is_ten_and_ordinary_xi_is_zero() -> None:
    field = _spread_field()
    # 98th percentile of 1..4 is 3.94. Every starter at that mark is a 10.
    assert squad_score_for_xi([3.94] * 11, field) == 10.0
    assert squad_score_for_xi([10.0] * 11, field) == 10.0
    # 25th percentile is 1.75, so an XI below that scores 0.
    assert squad_score_for_xi([1.0] * 11, field) == 0.0


def test_squad_score_ignores_players_without_a_fixture() -> None:
    assert squad_score_for_xi([2.5] * 11, [0.0, 0.0, 1.0, 2.0, 3.0, 4.0]) == 3.4


def test_squad_score_flat_field_is_five() -> None:
    assert squad_score_for_xi([3.0] * 11, [3.0, 3.0, 3.0]) == 5.0
    assert squad_score_for_xi([], []) == 0.0


def _outlook(name: str, projection: float, **flags: bool) -> StarterOutlook:
    return StarterOutlook(name=name, projection=projection, **flags)


def test_squad_score_reason_for_a_premium_xi_says_all_eleven_are_strong() -> None:
    starters = [_outlook("Haaland", 3.94)] + [_outlook(f"P{i}", 3.94) for i in range(10)]
    scored = explain_squad_score(starters, _spread_field())
    assert scored.value == 10.0
    assert scored.notes.added == (
        "All 11 starters project 3.9 points, about 0.4 above the 3.5 points a strong pick needs.",
    )
    assert scored.notes.short_of_10 == ()
    assert scored.reason == scored.notes.added[0]


def test_squad_score_notes_list_each_reason_it_is_short_of_10() -> None:
    starters = [_outlook("Haaland", 3.94)] + [_outlook(f"P{i}", 3.2) for i in range(8)]
    starters += [_outlook("Gordon", 0.0, blank=True), _outlook("Saka", 1.0, unlikely=True)]
    scored = explain_squad_score(starters, _spread_field())
    assert scored.notes.added == (
        "Haaland projects 3.9 points, about 0.4 above the 3.5 points a strong pick needs.",
    )
    assert scored.notes.short_of_10 == (
        "Gordon has no game this week, so that place adds nothing.",
        "Saka might not play, which cuts the projected points.",
        "P0, P1, P2, P3, P4, P5, P6 and P7 each project 3.2 points, "
        "about 0.3 short of the 3.5 points a strong pick needs.",
    )


def test_squad_score_reason_for_a_flat_field_and_for_no_field() -> None:
    flat = explain_squad_score([_outlook(f"P{i}", 3.0) for i in range(11)], [3.0, 3.0, 3.0])
    assert flat.value == 5.0
    assert flat.reason == "Players with a game all look the same this week, so this side sits in the middle."
    empty = explain_squad_score([], [])
    assert empty.value == 0.0
    assert empty.reason == "Not enough players have a game this week to score this side."


def test_squad_score_reason_says_why_the_leading_picks_are_strong() -> None:
    starters = [
        _outlook("Tavernier", 3.94, fixture=0.85, xgi=0.9),
        _outlook("N.Jackson", 3.8, form=0.8),
        _outlook("Salah", 3.7),
        _outlook("Saka", 3.6),
    ]
    starters += [_outlook(f"P{i}", 2.0) for i in range(7)]
    scored = explain_squad_score(starters, _spread_field())
    assert scored.notes.added == (
        "4 starters are strong picks. Tavernier projects 3.9 points, "
        "with an easy fixture and strong underlying numbers, "
        "about 0.4 above the 3.5 points a strong pick needs.",
        "N.Jackson projects 3.8 points, with strong recent form, "
        "about 0.3 above the 3.5 points a strong pick needs.",
        "Salah and Saka are strong picks too, both on at least 3.6 points.",
    )
    assert "others" not in scored.reason
    assert scored.notes.short_of_10 == (
        "P0, P1, P2, P3, P4, P5 and P6 each project 2.0 points, "
        "about 1.5 short of the 3.5 points a strong pick needs. "
        "That is what keeps this off a 10.",
    )


def _projected(
    player_id: int,
    name: str,
    *,
    proj: float = 4.0,
    fixture_count: int = 1,
    avail: float = 1.0,
    share: float = 1.0,
    xgi: float = 0.5,
) -> PlayerProjection:
    gw1 = GameweekProjection(
        gw=1,
        proj=proj,
        fixture_count=fixture_count,
        availability=avail,
        playing_share=share,
        scores={
            "form": 0.5,
            "fixture": 0.5,
            "home": 0.5,
            "xgi": xgi,
            "value": 0.5,
            "minutes": share,
            "trend": 0.0,
        },
    )
    return PlayerProjection(
        id=player_id,
        web_name=name,
        first_name="",
        second_name="",
        team_id=1,
        team_short="ARS",
        position_id=3,
        now_cost=80,
        selected_by_percent=10.0,
        form=4.0,
        status="a" if avail > 0 else "i",
        news="",
        chance_of_playing_next_round=int(avail * 100),
        can_transact=True,
        removed=False,
        proj=proj,
        by_gw=(gw1,),
        effective_weights=DEFAULT_WEIGHTS,
    )


def test_score_starting_xi_names_the_blank_and_matches_the_number() -> None:
    players = [
        _projected(i, f"P{i}", proj=2.0 + (i % 10) * 0.4, xgi=(i % 10) / 10)
        for i in range(1, 40)
    ]
    players[0] = _projected(1, "Gordon", proj=0.0, fixture_count=0)
    xi = list(range(1, 12))
    scored = score_starting_xi(xi, players)
    by_id = {player.id: player for player in players}
    field = [player.by_gw[0].proj for player in players]
    assert scored.value == squad_score_for_xi([by_id[pid].by_gw[0].proj for pid in xi], field)
    assert "Gordon" in scored.reason
    assert "no game" in scored.reason


def test_xi_expected_points_sums_projections() -> None:
    players = [_projected(1, "Salah", proj=7.0)]
    result = xi_expected_points([1, 2], players)
    assert result["players"][0]["id"] == 1
    assert result["players"][0]["proj"] == 7.0
    assert result["players"][-1]["id"] == 2
    assert result["players"][-1]["proj"] == 0.0
    assert result["total"] == 7.0


def _picked_squad(captain: int = 1, vice: int = 2) -> list[dict]:
    return [
        {"element": i, "squad_position": i, "is_captain": i == captain, "is_vice_captain": i == vice}
        for i in range(1, 16)
    ]


def test_squad_projected_points_counts_the_xi_and_doubles_the_captain() -> None:
    players = [_projected(i, f"P{i}", proj=float(i)) for i in range(1, 16)]
    result = squad_projected_points(_picked_squad(captain=11, vice=10), players)
    assert result["total"] == round(sum(range(1, 12)) + 11, 1)
    assert result["captain_id"] == 11
    assert result["by_player"][15] == 15.0


def test_squad_projected_points_hands_the_armband_to_the_vice_when_the_captain_blanks() -> None:
    players = [_projected(i, f"P{i}", proj=0.0 if i == 1 else 2.0) for i in range(1, 16)]
    result = squad_projected_points(_picked_squad(captain=1, vice=2), players)
    assert result["captain_id"] == 2
    assert result["total"] == 2.0 * 10 + 2.0


def test_squad_projected_points_applies_triple_captain_and_bench_boost() -> None:
    players = [_projected(i, f"P{i}", proj=1.0) for i in range(1, 16)]
    assert squad_projected_points(_picked_squad(), players, active_chip="3xc")["total"] == 11 + 2
    assert squad_projected_points(_picked_squad(), players, active_chip="bboost")["total"] == 15 + 1


def test_parse_weights_query_valid() -> None:
    assert parse_weights_query('{"form": 0.4, "xgi": 0.6}') == {"form": 0.4, "xgi": 0.6}


def test_parse_weights_query_rejects_bad_input() -> None:
    for raw in ("{", "[1, 2]", '{"luck": 1}', '{"form": -0.1}', '{"form": "high"}'):
        with pytest.raises(HTTPException) as err:
            parse_weights_query(raw)
        assert err.value.status_code == 422, raw


