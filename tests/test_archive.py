from fplcore.archive import archive_folder, parse_season, previous_seasons

TEAMS = "code,id,name,short_name\n3,1,Arsenal,ARS\n14,12,Liverpool,LIV\n"
FIXTURES = (
    "id,event,kickoff_time,team_h,team_a,team_h_score,team_a_score,team_h_difficulty,team_a_difficulty\n"
    "7,1,2025-08-16T14:00:00Z,12,1,4,2,4,5\n"
    "8,2,,1,12,,,4,5\n"
)
PLAYERS = "id,code\n381,118748\n5,223340\n900,1\n"
MERGED = (
    "name,position,element,fixture,opponent_team,was_home,round,minutes,starts,total_points,"
    "goals_scored,assists,clean_sheets,goals_conceded,bonus,saves,expected_goals,expected_assists,value\n"
    "Salah,MID,381,7,1,True,1,90,1,13,1,1,0,2,3,0,0.80,0.40,145\n"
    "Saka,MID,5,7,12,False,1,90,1,2,0,0,0,4,0,0,0.30,,100\n"
    "Bench,DEF,5,8,12,True,2,0,0,0,0,0,0,0,0,0,0.00,0.00,100\n"
    "Coach,AM,900,7,1,True,1,90,0,3,0,0,0,0,0,0,,,15\n"
)


def test_archive_rows_are_keyed_by_stable_codes() -> None:
    season = parse_season(
        "2025/26", teams_csv=TEAMS, fixtures_csv=FIXTURES, players_csv=PLAYERS, merged_gw_csv=MERGED
    )
    by_code = {row["player_code"]: row for row in season.matches}
    assert set(by_code) == {118748, 223340}
    salah = by_code[118748]
    assert (salah["team_code"], salah["opponent_code"], salah["was_home"]) == (14, 3, True)
    assert salah["expected_goals"] == 0.8
    assert salah["defensive_contribution"] is None
    saka = by_code[223340]
    assert (saka["team_code"], saka["opponent_code"], saka["was_home"]) == (3, 14, False)
    assert saka["expected_assists"] is None
    unplayed = next(row for row in season.fixtures if row["id"] == 8)
    assert unplayed["home_score"] is None and unplayed["kickoff_time"] is None
    assert {team["code"] for team in season.teams} == {3, 14}


def test_previous_seasons_count_back_from_the_current_one() -> None:
    assert previous_seasons("2026/27", 3) == ["2025/26", "2024/25", "2023/24"]
    assert previous_seasons("2000/01", 1) == ["1999/00"]
    assert archive_folder("2025/26") == "2025-26"
