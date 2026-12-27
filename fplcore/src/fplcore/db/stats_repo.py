from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from psycopg import Connection
from psycopg.types.json import Json

from fplcore.constants import DC_THRESHOLD
from fplcore.db.repos import current_season_id
from fplcore.gameweeks import pick_started_gameweek, pick_upcoming_gameweek


def total_players(conn: Connection) -> int:
    row = conn.execute(
        "select total_players from seasons where is_current = true limit 1"
    ).fetchone()
    return int(row["total_players"]) if row and row["total_players"] else 0


def season_gameweeks(conn: Connection, season_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "select * from gameweeks where season_id = %s order by id",
        [season_id],
    )
    return [dict(row) for row in rows]


def current_gameweeks(conn: Connection) -> list[dict[str, Any]]:
    """This season's gameweeks, or none before the first ingest."""
    rows = conn.execute(
        """
        select g.id, g.deadline_time
          from gameweeks as g
          join seasons as s on s.id = g.season_id
         where s.is_current = true
         order by g.id
        """
    )
    return [dict(row) for row in rows]


def upcoming_gameweek(conn: Connection, season_id: str, now: datetime | None = None) -> dict[str, Any] | None:
    chosen = pick_upcoming_gameweek(season_gameweeks(conn, season_id), now or datetime.now(UTC))
    return dict(chosen) if chosen is not None else None


def started_gameweek(conn: Connection, season_id: str, now: datetime | None = None) -> dict[str, Any] | None:
    chosen = pick_started_gameweek(season_gameweeks(conn, season_id), now or datetime.now(UTC))
    return dict(chosen) if chosen is not None else None


def next_gw_id(conn: Connection, season_id: str) -> int:
    chosen = upcoming_gameweek(conn, season_id)
    if chosen:
        return int(chosen["id"])
    return 1


def current_player_rows(conn: Connection, *, position: int | None = None) -> list[dict[str, Any]]:
    season = current_season_id(conn)
    sql = """
        select p.id, p.web_name, p.team_id, t.short_name as team_short, p.position_id,
               p.now_cost, p.selected_by_percent, p.transfers_in_event, p.transfers_out_event,
               p.cost_change_event, p.cost_change_start, p.form, p.event_points,
               p.total_points, p.points_per_game, p.goals_scored, p.assists, p.clean_sheets, p.bonus, p.bps,
               p.defensive_contribution, p.minutes, p.starts,
               p.expected_goals, p.expected_assists, p.expected_goal_involvements,
               p.penalties_order, p.corners_and_indirect_freekicks_order, p.direct_freekicks_order,
               p.status, p.chance_of_playing_next_round, p.news
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s
    """
    params: list[Any] = [season]
    if position:
        sql += " and p.position_id = %s"
        params.append(position)
    return [dict(r) for r in conn.execute(sql, params)]


def snapshot_transfer_rows(conn: Connection) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    season = current_season_id(conn)
    dates = list(
        conn.execute(
            """
            select distinct snapshot_date
              from player_daily_snapshots
             where season_id = %s
             order by snapshot_date desc
             limit 2
            """,
            [season],
        )
    )
    if not dates:
        return {}, {}
    latest = dates[0]["snapshot_date"]
    previous = dates[1]["snapshot_date"] if len(dates) > 1 else None

    def load(day: Any) -> dict[int, dict[str, Any]]:
        rows = conn.execute(
            """
            select player_id, now_cost, transfers_in_event, transfers_out_event
              from player_daily_snapshots
             where season_id = %s and snapshot_date = %s
            """,
            [season, day],
        )
        return {int(r["player_id"]): dict(r) for r in rows}

    today = load(latest)
    yday = load(previous) if previous else {}
    return today, yday


def recent_aggregates(
    conn: Connection, *, last_n: int = 6, position: int | None = None
) -> list[dict[str, Any]]:
    season = current_season_id(conn)
    def_th = DC_THRESHOLD[2]
    mid_th = DC_THRESHOLD[3]
    sql = """
        with latest as (
          select coalesce(max(round), 0) as r
            from player_gameweek_stats
           where season_id = %s
        )
        select p.id, p.web_name, p.team_id, t.short_name as team_short, p.position_id,
               p.now_cost, p.selected_by_percent, p.form, p.minutes, p.starts,
               p.bonus, p.bps, p.goals_scored, p.assists,
               p.expected_goals, p.expected_assists, p.expected_goal_involvements,
               coalesce(sum(g.minutes), 0) as recent_minutes,
               coalesce(sum(g.total_points), 0) as recent_points,
               coalesce(sum(g.starts), 0) as recent_starts,
               count(g.fixture_id) as recent_matches,
               coalesce(sum(g.bonus), 0) as recent_bonus,
               coalesce(sum(g.bps), 0) as recent_bps,
               coalesce(sum(g.defensive_contribution), 0) as recent_dc,
               coalesce(sum(g.expected_goal_involvements), 0) as recent_xgi,
               coalesce(sum(
                 case when g.starts > 0
                       and g.defensive_contribution >= (
                         case p.position_id
                           when 2 then %s
                           when 3 then %s
                           when 4 then %s
                           else 999
                         end
                       )
                      then 1 else 0 end
               ), 0) as dc_hits,
               coalesce(sum(case when g.starts > 0 then 1 else 0 end), 0) as dc_starts
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
          left join player_gameweek_stats g
            on g.season_id = p.season_id and g.player_id = p.id
           and g.round > (select r from latest) - %s
         where p.season_id = %s
    """
    params: list[Any] = [season, def_th, mid_th, mid_th, last_n, season]
    if position:
        sql += " and p.position_id = %s"
        params.append(position)
    sql += """
         group by p.season_id, p.id, t.short_name
    """
    return [dict(r) for r in conn.execute(sql, params)]


def next_event_fixtures(conn: Connection) -> dict[int, list[dict[str, Any]]]:
    season = current_season_id(conn)
    gw = next_gw_id(conn, season)
    rows = conn.execute(
        """
        select f.team_h, f.team_a, f.team_h_difficulty, f.team_a_difficulty,
               th.short_name as home_short, ta.short_name as away_short
          from fixtures f
          join teams th on th.season_id = f.season_id and th.id = f.team_h
          join teams ta on ta.season_id = f.season_id and ta.id = f.team_a
         where f.season_id = %s and f.event = %s
        """,
        [season, gw],
    )
    by_team: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        home = {
            "opponent": row["away_short"],
            "fdr": int(row["team_h_difficulty"]),
            "is_home": True,
        }
        away = {
            "opponent": row["home_short"],
            "fdr": int(row["team_a_difficulty"]),
            "is_home": False,
        }
        by_team.setdefault(int(row["team_h"]), []).append(home)
        by_team.setdefault(int(row["team_a"]), []).append(away)
    return by_team


def upcoming_fixtures_by_team(
    conn: Connection, *, horizon: int = 3
) -> tuple[list[int], dict[int, dict[int, list[dict[str, Any]]]]]:
    """Next `horizon` gameweeks, grouped by team then gameweek. An empty week is a blank."""
    season = current_season_id(conn)
    start = next_gw_id(conn, season)
    gameweeks = list(range(start, start + horizon))
    by_team: dict[int, dict[int, list[dict[str, Any]]]] = {}
    for row in fixtures_for(conn, season, gameweeks):
        event = row.get("event")
        if event is None:
            continue
        gw = int(event)
        home = {"opponent": row["away_short"], "fdr": int(row["team_h_difficulty"]), "is_home": True}
        away = {"opponent": row["home_short"], "fdr": int(row["team_a_difficulty"]), "is_home": False}
        by_team.setdefault(int(row["team_h"]), {}).setdefault(gw, []).append(home)
        by_team.setdefault(int(row["team_a"]), {}).setdefault(gw, []).append(away)
    return gameweeks, by_team


def fixtures_for(
    conn: Connection,
    season: str,
    gws: list[int],
    team: int | None = None,
) -> list[dict[str, Any]]:
    """Fixtures in the given gameweeks, plus unscheduled ones (event is null)."""
    sql = """
        select f.id, f.event, f.kickoff_time, f.team_h, f.team_a,
               f.team_h_difficulty, f.team_a_difficulty, f.finished,
               th.short_name as home_short, ta.short_name as away_short
          from fixtures f
          join teams th on th.season_id = f.season_id and th.id = f.team_h
          join teams ta on ta.season_id = f.season_id and ta.id = f.team_a
         where f.season_id = %s
           and (f.event = any(%s) or f.event is null)
    """
    params: list[Any] = [season, gws]
    if team is not None:
        sql += " and (f.team_h = %s or f.team_a = %s)"
        params.extend([team, team])
    sql += " order by f.event nulls last, f.kickoff_time nulls last, f.id"
    return [dict(row) for row in conn.execute(sql, params)]


def gameweek_meta_rows(conn: Connection) -> list[dict[str, Any]]:
    season = current_season_id(conn)
    rows = conn.execute(
        """
        select id, average_entry_score, highest_score, most_captained, finished
          from gameweeks
         where season_id = %s
         order by id
        """,
        [season],
    )
    return [dict(r) for r in rows]


def latest_crowd_captain(conn: Connection) -> dict[str, Any] | None:
    season = current_season_id(conn)
    row = conn.execute(
        """
        select g.id as event, g.most_captained, p.web_name, p.event_points, t.short_name as team_short
          from gameweeks g
          join players p on p.season_id = g.season_id and p.id = g.most_captained
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where g.season_id = %s and g.most_captained is not null
         order by g.id desc
         limit 1
        """,
        [season],
    ).fetchone()
    return dict(row) if row else None


def player_names(conn: Connection, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    season = current_season_id(conn)
    rows = conn.execute(
        "select id, web_name from players where season_id = %s and id = any(%s)",
        [season, ids],
    )
    return {int(r["id"]): r["web_name"] for r in rows}


def player_match_rows(
    conn: Connection,
    season: str,
    player_id: int,
    min_round: int | None = None,
) -> list[dict[str, Any]]:
    """One row per fixture, newest first. FDR is the player's side of the fixture."""
    sql = """
        select m.round,
               opp.short_name as opponent,
               m.was_home,
               case when m.was_home then f.team_h_difficulty else f.team_a_difficulty end as fdr,
               m.minutes,
               m.total_points,
               m.goals_scored,
               m.assists,
               m.clean_sheets,
               m.bonus
          from player_match_points m
          join fixtures f on f.season_id = m.season_id and f.id = m.fixture_id
          join teams opp on opp.season_id = m.season_id and opp.id = m.opponent_team
         where m.season_id = %s and m.player_id = %s
    """
    params: list[Any] = [season, player_id]
    if min_round is not None:
        sql += " and m.round >= %s"
        params.append(min_round)
    sql += " order by m.round desc, m.fixture_id desc"
    return [dict(row) for row in conn.execute(sql, params)]


# Column and table for each figure a chart can show. The xG columns only cover the latest rounds, because
# player_gameweek_stats is pruned.
_ROUND_VALUES = {
    "points": ("total_points", "player_match_points"),
    "minutes": ("minutes", "player_match_points"),
    "xg": ("expected_goals", "player_gameweek_stats"),
    "xa": ("expected_assists", "player_gameweek_stats"),
    "xgi": ("expected_goal_involvements", "player_gameweek_stats"),
}


def round_values(conn: Connection, season: str, player_ids: list[int], figure: str) -> dict[int, dict[int, float]]:
    """One figure per player per finished gameweek, a double added up. A gameweek with no match is left out.

    FPL lists a match before it is played, with zeros, so an unfinished gameweek would show false blanks.
    The nightly sync skips players whose minutes have not changed, so an injured player's zeros are not stored.
    Those are filled in here, for gameweeks after the last stored one in which the club did play.
    """
    column, table = _ROUND_VALUES[figure]
    rows = conn.execute(
        f"""
        select s.player_id, s.round, sum(s.{column}) as value
          from {table} s
          join gameweeks g on g.season_id = s.season_id and g.id = s.round and g.finished
         where s.season_id = %s and s.player_id = any(%s)
         group by s.player_id, s.round
        """,
        [season, player_ids],
    ).fetchall()
    found: dict[int, dict[int, float]] = {}
    for row in map(dict, rows):
        found.setdefault(int(row["player_id"]), {})[int(row["round"])] = round(float(row["value"]), 2)
    missed = conn.execute(
        f"""
        select p.id, g.id as round
          from players p
          join gameweeks g on g.season_id = p.season_id and g.finished
         where p.season_id = %(season)s and p.id = any(%(ids)s)
           -- Synced and unchanged since, so every later match was missed. Otherwise the sync is only behind.
           and p.minutes > 0 and p.history_minutes = p.minutes
           and g.id >= (select min(round) from {table} where season_id = %(season)s)
           and g.id > coalesce(
               (select max(s.round) from {table} s where s.season_id = p.season_id and s.player_id = p.id), 0
           )
           and exists (
               select 1 from fixtures f
                where f.season_id = p.season_id and f.event = g.id and f.finished
                  and p.team_id in (f.team_h, f.team_a)
           )
        """,
        {"season": season, "ids": player_ids},
    ).fetchall()
    for row in map(dict, missed):
        found.setdefault(int(row["id"]), {})[int(row["round"])] = 0.0
    return found


def player_round_points(
    conn: Connection, player_ids: list[int], rounds: list[int]
) -> dict[tuple[int, int], int]:
    if not player_ids or not rounds:
        return {}
    season = current_season_id(conn)
    rows = conn.execute(
        """
        select player_id, round, total_points as pts
          from player_gw_points
         where season_id = %s and player_id = any(%s) and round = any(%s)
        """,
        [season, player_ids, rounds],
    )
    return {(int(r["player_id"]), int(r["round"])): int(r["pts"]) for r in rows}


def get_entry_event_picks(conn: Connection, entry_id: int, events: list[int]) -> dict[int, dict[str, Any]]:
    if not events:
        return {}
    rows = conn.execute(
        """
        select event, picks, active_chip
          from entry_event_picks
         where entry_id = %s and event = any(%s)
        """,
        [entry_id, events],
    )
    return {int(r["event"]): {"picks": r["picks"], "active_chip": r["active_chip"]} for r in rows}


def put_entry_event_picks(
    conn: Connection,
    entry_id: int,
    event: int,
    picks: list[dict[str, Any]],
    active_chip: str | None,
) -> None:
    conn.execute(
        """
        insert into entry_event_picks (entry_id, event, picks, active_chip, fetched_at)
        values (%s, %s, %s, %s, now())
        on conflict (entry_id, event) do update set
          picks = excluded.picks, active_chip = excluded.active_chip, fetched_at = now()
        """,
        [entry_id, event, Json(picks), active_chip],
    )


def missing_entry_events(conn: Connection, entry_id: int, events: list[int]) -> list[int]:
    if not events:
        return []
    have = set(get_entry_event_picks(conn, entry_id, events))
    return [event for event in events if event not in have]


def fixture_refresh_at(conn: Connection) -> datetime | None:
    """When the fixtures job last stored scores. None if that job has not succeeded."""
    row = conn.execute(
        """
        select finished_at
          from ingest_runs
         where job = 'fixtures' and ok is true and finished_at is not null
         order by finished_at desc
         limit 1
        """
    ).fetchone()
    if row is None or row["finished_at"] is None:
        return None
    finished = row["finished_at"]
    if not isinstance(finished, datetime):
        return None
    return finished


def finished_team_fixtures(
    conn: Connection,
    season: str,
    team_id: int,
    venue: str,
) -> tuple[list[dict[str, Any]], int]:
    """Finished scored matches for one club, plus how many are still in progress.

    Live and unscheduled fixtures are not in the list. The caller sorts and limits.
    """
    venue_sql, venue_params = _venue_filter(venue, team_id)
    rows = conn.execute(
        """
        select f.id as fixture_id,
               f.event as gw,
               f.kickoff_time,
               f.team_h_score as home_score,
               f.team_a_score as away_score,
               case when f.team_h = %s then 'home' else 'away' end as venue,
               case when f.team_h = %s then ta.short_name else th.short_name end as opponent,
               case when f.team_h = %s then ta.name else th.name end as opponent_name,
               case when f.team_h = %s then f.team_h_score else f.team_a_score end as goals_for,
               case when f.team_h = %s then f.team_a_score else f.team_h_score end as goals_against
          from fixtures f
          join teams th on th.season_id = f.season_id and th.id = f.team_h
          join teams ta on ta.season_id = f.season_id and ta.id = f.team_a
         where f.season_id = %s
           and f.finished = true
           and f.team_h_score is not null
           and f.team_a_score is not null
           and """
        + venue_sql,
        [team_id, team_id, team_id, team_id, team_id, season, *venue_params],
    ).fetchall()
    in_progress = conn.execute(
        """
        select count(*) as n
          from fixtures f
         where f.season_id = %s
           and f.started is true
           and f.finished = false
           and """
        + venue_sql,
        [season, *venue_params],
    ).fetchone()
    playing = int(in_progress["n"]) if in_progress else 0
    return [dict(row) for row in rows], playing


def _venue_filter(venue: str, team_id: int) -> tuple[str, list[Any]]:
    if venue == "home":
        return "f.team_h = %s", [team_id]
    if venue == "away":
        return "f.team_a = %s", [team_id]
    return "(f.team_h = %s or f.team_a = %s)", [team_id, team_id]


def unfinished_matches(conn: Connection, season: str, gameweek: int) -> int:
    """Matches of one gameweek without a final result in the stored data."""
    row = conn.execute(
        "select count(*) as open from fixtures where season_id = %s and event = %s and finished = false",
        [season, gameweek],
    ).fetchone()
    return int(cast(dict[str, Any], row)["open"]) if row else 0


def finished_fixtures(conn: Connection, season: str) -> list[dict[str, Any]]:
    """Every finished, scored league fixture this season, with both clubs' short names."""
    rows = conn.execute(
        """
        select f.id, f.event, f.kickoff_time, f.team_h, f.team_a,
               f.team_h_score, f.team_a_score,
               th.short_name as home_short, ta.short_name as away_short
          from fixtures f
          join teams th on th.season_id = f.season_id and th.id = f.team_h
          join teams ta on ta.season_id = f.season_id and ta.id = f.team_a
         where f.season_id = %s
           and f.finished = true
           and f.team_h_score is not null
           and f.team_a_score is not null
        """,
        [season],
    )
    return [dict(row) for row in rows]


def team_xg_by_fixture(conn: Connection, season: str) -> list[dict[str, Any]]:
    """Summed player xG per club per fixture, over the rounds kept in player_gameweek_stats."""
    rows = conn.execute(
        """
        select g.fixture_id, min(g.round) as round,
               case when g.was_home then f.team_h else f.team_a end as team_id,
               sum(g.expected_goals) as xg
          from player_gameweek_stats g
          join fixtures f on f.season_id = g.season_id and f.id = g.fixture_id
         where g.season_id = %s
         group by g.fixture_id, case when g.was_home then f.team_h else f.team_a end
        """,
        [season],
    )
    return [dict(row) for row in rows]


def player_window_totals(conn: Connection, season: str, last_n: int) -> dict[int, dict[str, Any]]:
    """Per-player sums over the latest `last_n` rounds in player_gameweek_stats."""
    rows = conn.execute(
        """
        with latest as (
          select coalesce(max(round), 0) as r from player_gameweek_stats where season_id = %s
        )
        select g.player_id,
               count(*) filter (where g.minutes > 0) as apps,
               sum(g.minutes) as minutes, sum(g.starts) as starts,
               sum(g.total_points) as total_points, sum(g.goals_scored) as goals_scored,
               sum(g.assists) as assists, sum(g.clean_sheets) as clean_sheets,
               sum(g.bonus) as bonus, sum(g.bps) as bps, sum(g.saves) as saves,
               sum(g.defensive_contribution) as defensive_contribution,
               sum(g.expected_goals) as expected_goals, sum(g.expected_assists) as expected_assists,
               min(g.round) as from_gw, max(g.round) as to_gw
          from player_gameweek_stats g
         where g.season_id = %s and g.round > (select r from latest) - %s
         group by g.player_id
        """,
        [season, season, last_n],
    )
    return {int(row["player_id"]): dict(row) for row in rows}


def player_recent_matches(conn: Connection, season: str, player_id: int, limit: int) -> list[dict[str, Any]]:
    """Latest wide match rows for one player, newest first, with the opponent and score."""
    rows = conn.execute(
        """
        select g.round, g.was_home, g.minutes, g.starts, g.total_points, g.goals_scored,
               g.assists, g.clean_sheets, g.bonus, g.bps, g.saves, g.defensive_contribution,
               g.expected_goals, g.expected_assists, opp.short_name as opponent,
               case when g.was_home then f.team_h_score else f.team_a_score end as goals_for,
               case when g.was_home then f.team_a_score else f.team_h_score end as goals_against
          from player_gameweek_stats g
          join fixtures f on f.season_id = g.season_id and f.id = g.fixture_id
          join teams opp on opp.season_id = g.season_id and opp.id = g.opponent_team
         where g.season_id = %s and g.player_id = %s
         order by g.round desc, f.kickoff_time desc nulls last
         limit %s
        """,
        [season, player_id, limit],
    )
    return [dict(row) for row in rows]


def player_season_matches(
    conn: Connection,
    season: str,
    player_id: int,
    opponent_team: int | None = None,
) -> list[dict[str, Any]]:
    """Season-long per-fixture rows for one player, newest first, with FDR and the score."""
    sql = """
        select m.round, m.was_home, m.minutes, m.starts, m.total_points, m.goals_scored,
               m.assists, m.clean_sheets, m.bonus, m.opponent_team,
               opp.short_name as opponent,
               case when m.was_home then f.team_h_difficulty else f.team_a_difficulty end as fdr,
               case when m.was_home then f.team_h_score else f.team_a_score end as goals_for,
               case when m.was_home then f.team_a_score else f.team_h_score end as goals_against
          from player_match_points m
          join fixtures f on f.season_id = m.season_id and f.id = m.fixture_id
          join teams opp on opp.season_id = m.season_id and opp.id = m.opponent_team
         where m.season_id = %s and m.player_id = %s
    """
    params: list[Any] = [season, player_id]
    if opponent_team is not None:
        sql += " and m.opponent_team = %s"
        params.append(opponent_team)
    sql += " order by m.round desc, f.kickoff_time desc nulls last"
    return [dict(row) for row in conn.execute(sql, params)]


def recent_rounds(conn: Connection, season: str, limit: int) -> list[int]:
    """The latest gameweeks with match detail, newest first."""
    rows = conn.execute(
        "select distinct round from player_gameweek_stats where season_id = %s order by round desc limit %s",
        [season, limit],
    )
    return [int(row["round"]) for row in rows]


def recent_match_rows(
    conn: Connection, season: str, player_ids: list[int], rounds: list[int]
) -> dict[int, list[dict[str, Any]]]:
    """Match rows for several players over the given gameweeks, newest first, in one query."""
    if not player_ids or not rounds:
        return {}
    rows = conn.execute(
        """
        select g.player_id, g.round, g.minutes, g.starts, g.total_points, g.goals_scored, g.assists,
               g.clean_sheets, g.bonus, g.saves, g.defensive_contribution,
               g.expected_goals, g.expected_assists
          from player_gameweek_stats g
         where g.season_id = %s and g.player_id = any(%s) and g.round = any(%s)
         order by g.round desc, g.fixture_id desc
        """,
        [season, player_ids, rounds],
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["player_id"]), []).append(dict(row))
    return grouped


def season_hauls(conn: Connection, season: str, player_ids: list[int], points: int) -> dict[int, int]:
    """How many matches each player has scored at least `points` in this season."""
    if not player_ids:
        return {}
    rows = conn.execute(
        """
        select player_id, count(*) as hauls
          from player_match_points
         where season_id = %s and player_id = any(%s) and total_points >= %s
         group by player_id
        """,
        [season, player_ids, points],
    )
    return {int(row["player_id"]): int(row["hauls"]) for row in rows}
