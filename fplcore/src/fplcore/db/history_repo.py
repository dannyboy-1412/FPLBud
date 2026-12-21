"""Previous seasons: load the archive, and read it back by stable player and club codes."""

from __future__ import annotations

from typing import Any

from psycopg import Connection

from fplcore.archive import PastSeason

_MATCH_COLUMNS = (
    "season_id", "player_code", "fixture_id", "round", "position_id", "team_code", "opponent_code",
    "was_home", "minutes", "starts", "total_points", "goals_scored", "assists", "clean_sheets",
    "goals_conceded", "bonus", "saves", "defensive_contribution", "expected_goals",
    "expected_assists", "value",
)
_FIXTURE_COLUMNS = (
    "season_id", "id", "event", "kickoff_time", "home_code", "away_code", "home_score",
    "away_score", "home_difficulty", "away_difficulty",
)
_TEAM_COLUMNS = ("season_id", "team_id", "code", "name", "short_name")


def loaded_past_seasons(conn: Connection) -> set[str]:
    rows = conn.execute("select distinct season_id from player_past_matches")
    return {str(row["season_id"]) for row in rows}


def replace_past_season(conn: Connection, season: PastSeason) -> int:
    """Replace one season's archive rows. Returns the number of match rows written."""
    for table in ("player_past_matches", "past_fixtures", "past_teams"):
        conn.execute(f"delete from {table} where season_id = %s", [season.season_id])
    _copy(conn, "past_teams", _TEAM_COLUMNS, season.teams)
    _copy(conn, "past_fixtures", _FIXTURE_COLUMNS, season.fixtures)
    _copy(conn, "player_past_matches", _MATCH_COLUMNS, season.matches)
    return len(season.matches)


def _copy(conn: Connection, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with conn.cursor() as cur, cur.copy(f"copy {table} ({', '.join(columns)}) from stdin") as copy:
        for row in rows:
            copy.write_row([row[column] for column in columns])


def past_player_matches(
    conn: Connection,
    player_code: int,
    *,
    opponent_code: int | None = None,
    seasons: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Appearances in earlier seasons, newest first, with the score from the player's side."""
    sql = """
        select m.season_id, m.round, m.was_home, m.minutes, m.starts, m.total_points,
               m.goals_scored, m.assists, m.clean_sheets, m.bonus, m.saves,
               m.defensive_contribution, m.expected_goals, m.expected_assists,
               m.opponent_code, m.team_code,
               coalesce(opp.short_name, '?') as opponent,
               case when m.was_home then f.home_score else f.away_score end as goals_for,
               case when m.was_home then f.away_score else f.home_score end as goals_against,
               case when m.was_home then f.home_difficulty else f.away_difficulty end as fdr,
               f.kickoff_time
          from player_past_matches m
          left join past_fixtures f on f.season_id = m.season_id and f.id = m.fixture_id
          left join past_teams opp on opp.season_id = m.season_id and opp.code = m.opponent_code
         where m.player_code = %s
    """
    params: list[Any] = [player_code]
    if opponent_code is not None:
        sql += " and m.opponent_code = %s"
        params.append(opponent_code)
    if seasons:
        sql += " and m.season_id = any(%s)"
        params.append(seasons)
    sql += " order by m.season_id desc, f.kickoff_time desc nulls last, m.round desc"
    return [dict(row) for row in conn.execute(sql, params)]


def past_meetings(conn: Connection, code: int, opponent_code: int) -> list[dict[str, Any]]:
    """Finished league meetings between two clubs in earlier seasons, newest first."""
    rows = conn.execute(
        """
        select f.season_id, f.event as round, f.kickoff_time,
               f.home_code = %s as was_home,
               case when f.home_code = %s then f.home_score else f.away_score end as goals_for,
               case when f.home_code = %s then f.away_score else f.home_score end as goals_against
          from past_fixtures f
         where ((f.home_code = %s and f.away_code = %s) or (f.home_code = %s and f.away_code = %s))
           and f.home_score is not null and f.away_score is not null
         order by f.season_id desc, f.kickoff_time desc nulls last
        """,
        [code, code, code, code, opponent_code, opponent_code, code],
    )
    return [dict(row) for row in rows]


def past_club_names(conn: Connection) -> list[dict[str, Any]]:
    """Every club in the archive, newest season first, one row per code."""
    rows = conn.execute(
        """
        select distinct on (code) code, name, short_name, season_id
          from past_teams
         order by code, season_id desc
        """
    )
    return [dict(row) for row in rows]
