from datetime import UTC, datetime

from fplcore.stats.analysis import (
    appearance_summary,
    finishing_read,
    position_ranks,
    season_lines,
    season_profile,
    trend,
)
from fplcore.stats.teams import form_line, league_table, team_matches, xg_lines


def _match(mins: int, pts: int, goals: int = 0, assists: int = 0, starts: int = 1) -> dict[str, object]:
    return {
        "minutes": mins,
        "starts": starts,
        "total_points": pts,
        "goals_scored": goals,
        "assists": assists,
        "clean_sheets": 0,
        "bonus": 0,
    }


def test_appearance_summary_counts_returns_hauls_and_early_subs() -> None:
    rows = [_match(90, 12, goals=2), _match(55, 2), _match(0, 0, starts=0), _match(90, 5, assists=1)]
    summary = appearance_summary(rows)
    assert summary["apps"] == 3
    assert summary["points"] == 19
    assert summary["points_per_app"] == 6.3
    assert summary["goal_or_assist_apps"] == 2
    assert summary["return_rate_pct"] == 67
    assert summary["hauls_10_plus"] == 1
    assert summary["blanks_2_or_less"] == 1
    assert summary["early_subs"] == 1
    assert "xg" not in summary


def test_season_profile_rates_and_finishing() -> None:
    profile = season_profile(
        {
            "minutes": 900,
            "total_points": 60,
            "goals_scored": 8,
            "assists": 2,
            "expected_goals": "5.00",
            "expected_assists": "1.50",
            "now_cost": 100,
            "points_per_game": "6.0",
        }
    )
    assert profile["xgi_per90"] == 0.65
    assert profile["goals_minus_xg"] == 3.0
    assert profile["points_per_m"] == 6.0
    assert finishing_read(profile["goals_minus_xg"], profile["xg"]) == "scoring_above_xg"
    assert finishing_read(0.5, 0.4) == "too_few_chances_to_judge"
    assert trend(0.9, 0.6) == "rising"
    assert trend(0.4, 0.6) == "falling"
    assert trend(None, 0.6) is None


def test_position_ranks_skip_players_short_of_minutes() -> None:
    peers = [
        {"id": 1, "minutes": 900, "total_points": 50, "form": 5, "now_cost": 80},
        {"id": 2, "minutes": 900, "total_points": 70, "form": 4, "now_cost": 120},
        {"id": 3, "minutes": 100, "total_points": 99, "form": 9, "now_cost": 45},
    ]
    ranks = position_ranks(1, peers, min_minutes=270)
    assert ranks["pool"] == 2
    assert ranks["points"] == 2
    assert ranks["form"] == 1
    assert ranks["points_per_m"] == 1
    assert position_ranks(3, peers, min_minutes=270)["note"] == "too few minutes to rank"


def test_season_lines_group_by_season_newest_first() -> None:
    rows = [
        {"season_id": "2024/25", **_match(90, 6, goals=1), "expected_goals": 0.5, "expected_assists": 0.1},
        {"season_id": "2025/26", **_match(90, 2)},
        {"season_id": "2025/26", **_match(80, 8, assists=1)},
    ]
    lines = season_lines(rows)
    assert [line["season"] for line in lines] == ["2025/26", "2024/25"]
    assert lines[0]["points"] == 10 and lines[0]["apps"] == 2
    assert lines[1]["xg"] == 0.5


def _fixture(fid: int, gw: int, home: int, away: int, hs: int, as_: int) -> dict[str, object]:
    shorts = {1: "ARS", 2: "LIV", 3: "MUN"}
    return {
        "id": fid,
        "event": gw,
        "kickoff_time": datetime(2026, 8, gw, tzinfo=UTC),
        "team_h": home,
        "team_a": away,
        "team_h_score": hs,
        "team_a_score": as_,
        "home_short": shorts[home],
        "away_short": shorts[away],
    }


def test_league_table_and_form_from_finished_scores() -> None:
    fixtures = [
        _fixture(1, 1, 1, 2, 2, 0),
        _fixture(2, 2, 3, 1, 1, 1),
        _fixture(3, 3, 2, 3, 3, 1),
    ]
    clubs = {1: "ARS", 2: "LIV", 3: "MUN"}
    table = league_table(fixtures, clubs)
    assert [row["team"] for row in table] == ["ARS", "LIV", "MUN"]
    assert table[0]["record"] == "1-1-0" and table[0]["points"] == 4
    assert table[0]["last5"] == "DW"
    defence = league_table(fixtures, clubs, sort="defence")
    assert defence[0]["team"] == "ARS"
    away = team_matches(fixtures, 1, "away")
    assert [match["score"] for match in away] == ["1-1"]
    line = form_line(team_matches(fixtures, 3))
    assert line["record"] == "0-1-1" and line["clean_sheets"] == 0 and line["failed_to_score"] == 0


def test_xg_lines_pair_both_sides_of_a_fixture() -> None:
    rows = [
        {"fixture_id": 1, "round": 1, "team_id": 1, "xg": 2.0},
        {"fixture_id": 1, "round": 1, "team_id": 2, "xg": 0.5},
        {"fixture_id": 2, "round": 2, "team_id": 1, "xg": 1.0},
        {"fixture_id": 2, "round": 2, "team_id": 3, "xg": 1.5},
    ]
    lines = xg_lines(rows)
    assert lines[1] == {"xg_matches": 2, "xg_pg": 1.5, "xga_pg": 1.0}
    assert xg_lines(rows, last_n=1)[1] == {"xg_matches": 1, "xg_pg": 1.0, "xga_pg": 1.5}
