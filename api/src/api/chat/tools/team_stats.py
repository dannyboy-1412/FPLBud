"""Club-level analysis: the league table with attack and defence rates, and one fixture's matchup."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from api.chat.context import pounds
from api.chat.tools.clubs import one_club, season_clubs
from api.chat.tools.common import ok
from api.chat.tools.reading import coverage_note, lookup_as_of
from api.services import ranked_players
from fplcore.chat.clubs import ClubRecord
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import DEFAULT_WEIGHTS, POSITION_SHORT
from fplcore.db.history_repo import past_meetings
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import finished_fixtures, team_xg_by_fixture
from fplcore.stats.analysis import result_letter, score_text
from fplcore.stats.teams import (
    TableSort,
    Venue,
    form_line,
    league_table,
    rank_of,
    team_matches,
    xg_lines,
)

XG_NOTE = "xG and xGA per game are summed player xG over the latest rounds kept in detail (up to 8)."


class TeamStatsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sort: TableSort = "table"
    venue: Venue = "all"
    last_n: int | None = Field(default=None, ge=1, le=38)
    limit: int | None = Field(default=None, ge=1, le=20)


def _table_run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = TeamStatsArgs.model_validate(args.model_dump())
    try:
        season = ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    clubs = {club.team_id: club.short_name for club in season_clubs(conn, season)}
    fixtures = finished_fixtures(conn, season)
    xg = xg_lines(team_xg_by_fixture(conn, season), last_n=parsed.last_n)
    table = league_table(
        fixtures, clubs, venue=parsed.venue, last_n=parsed.last_n, xg=xg, sort=parsed.sort
    )
    rows = [{key: value for key, value in row.items() if key != "team_id"} for row in table]
    notes = [XG_NOTE, "last5 is newest first, all venues."]
    notes.extend(coverage_note(conn, season, ctx.now))
    if parsed.sort != "table":
        notes.append(f"rank is the position when sorted by {parsed.sort}, not the league position.")
    return ok(
        {
            "sort": parsed.sort,
            "venue": parsed.venue,
            "last_n": parsed.last_n,
            "teams": rows[: parsed.limit or 20],
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=notes,
    )


get_team_stats = BoundTool(
    name="get_team_stats",
    description=(
        "League table for every club from finished matches this season: W-D-L, points, goals for and "
        "against per game, clean sheets, xG and xGA per game, and last-5 form. sort is table, attack, "
        "defence, xg, xga, clean_sheets or form; venue and last_n narrow the window. Use for 'leakiest "
        "defences', 'best attacks', 'who's in form', 'which teams keep clean sheets'."
    ),
    args_model=TeamStatsArgs,
    handler=_table_run,
    result_token_cap=2200,
)


class MatchupArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team: str = Field(min_length=2, max_length=40)
    opponent: str | None = Field(default=None, min_length=2, max_length=40)


def _matchup_run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = MatchupArgs.model_validate(args.model_dump())
    try:
        season = ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    clubs = season_clubs(conn, season)
    club = one_club(parsed.team, clubs)
    if not isinstance(club, ClubRecord):
        return club
    opponent: ClubRecord | None = None
    if parsed.opponent is not None:
        found = one_club(parsed.opponent, clubs)
        if not isinstance(found, ClubRecord):
            return found
        opponent = found
    fixture = _next_fixture(conn, season, club.team_id, opponent.team_id if opponent else None)
    if opponent is None:
        if fixture is None:
            return failure("NOT_FOUND", "That club has no fixture left this season.")
        opponent = next(item for item in clubs if item.team_id == fixture["opponent_id"])
    if club.team_id == opponent.team_id:
        return failure("INVALID_ARGUMENT", "A club cannot play itself.", hint="Name two different clubs.")
    fixtures = finished_fixtures(conn, season)
    xg = xg_lines(team_xg_by_fixture(conn, season))
    table = league_table(fixtures, {item.team_id: item.short_name for item in clubs}, xg=xg)
    attack = league_table(fixtures, {item.team_id: item.short_name for item in clubs}, xg=xg, sort="attack")
    defence = league_table(fixtures, {item.team_id: item.short_name for item in clubs}, xg=xg, sort="defence")
    club_home = bool(fixture["home"]) if fixture else None
    rated = _rated(ctx, conn)
    sides = []
    for side, home in ((club, club_home), (opponent, None if club_home is None else not club_home)):
        sides.append(
            _side(side, home, fixtures, xg, table, attack, defence, rated.get(side.team_id, []))
        )
    meetings = _meetings(conn, season, club, opponent, fixtures)
    return ok(
        {
            "fixture": {
                "gw": fixture["gw"] if fixture else None,
                "home_team": (club.short_name if club_home else opponent.short_name) if fixture else None,
                "fdr": {club.short_name: fixture["fdr"], opponent.short_name: fixture["opp_fdr"]}
                if fixture
                else None,
            },
            "sides": sides,
            "head_to_head": meetings,
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            XG_NOTE,
            "attack_rank and defence_rank are out of 20 by goals per game. Venue figures are each "
            "club's record at the venue it plays this fixture.",
            "key_players are the three with the best evidence for the next gameweek. Check one with analyse_player before backing him.",
        ],
    )


def _next_fixture(conn: Any, season: str, team_id: int, opponent_id: int | None) -> dict[str, Any] | None:
    sql = """
        select f.event, f.team_h, f.team_a, f.team_h_difficulty, f.team_a_difficulty
          from fixtures f
         where f.season_id = %s and f.finished = false and (f.team_h = %s or f.team_a = %s)
    """
    params: list[Any] = [season, team_id, team_id]
    if opponent_id is not None:
        sql += " and (f.team_h = %s or f.team_a = %s)"
        params.extend([opponent_id, opponent_id])
    sql += " order by f.event nulls last, f.kickoff_time nulls last limit 1"
    row = conn.execute(sql, params).fetchone()
    if row is None:
        return None
    home = int(row["team_h"]) == team_id
    return {
        "gw": int(row["event"]) if row["event"] is not None else None,
        "home": home,
        "opponent_id": int(row["team_a"] if home else row["team_h"]),
        "fdr": int(row["team_h_difficulty"] if home else row["team_a_difficulty"]),
        "opp_fdr": int(row["team_a_difficulty"] if home else row["team_h_difficulty"]),
    }


def _rated(ctx: ToolContext, conn: Any) -> dict[int, list[dict[str, Any]]]:
    """Every club's players, best rated for the next gameweek first."""
    by_team: dict[int, list[dict[str, Any]]] = {}
    for row in ranked_players(conn, weights=ctx.weights or DEFAULT_WEIGHTS, horizon=1):
        by_team.setdefault(int(row["team_id"]), []).append(row)
    return by_team


def _side(
    club: ClubRecord,
    home: bool | None,
    fixtures: list[dict[str, Any]],
    xg: dict[int, dict[str, Any]],
    table: list[dict[str, Any]],
    attack: list[dict[str, Any]],
    defence: list[dict[str, Any]],
    players: list[dict[str, Any]],
) -> dict[str, Any]:
    matches = team_matches(fixtures, club.team_id)
    season = form_line(matches)
    recent = form_line(matches[:5])
    venue: Venue = "home" if home else "away"
    at_venue = form_line(team_matches(fixtures, club.team_id, venue)) if home is not None else None
    side: dict[str, Any] = {
        "team": club.name,
        "short": club.short_name,
        "league_position": rank_of(table, club.team_id),
        "attack_rank": rank_of(attack, club.team_id),
        "defence_rank": rank_of(defence, club.team_id),
        "season": {
            key: season[key]
            for key in (
                "played",
                "record",
                "goals_for_pg",
                "goals_against_pg",
                "clean_sheet_pct",
                "failed_to_score",
            )
        },
        "last5": {
            "record": recent["record"],
            "goals_for": recent["goals_for"],
            "goals_against": recent["goals_against"],
            "matches": [
                {key: match[key] for key in ("gw", "opp", "home", "score")} for match in matches[:5]
            ],
        },
        **xg.get(club.team_id, {}),
        "key_players": [
            {
                "id": int(row["id"]),
                "name": row["web_name"],
                "pos": POSITION_SHORT.get(int(row["position_id"]), "?"),
                "price_m": pounds(row["now_cost"]),
                "tier": row.get("tier"),
            }
            for row in players
            if row.get("status") in {"a", "d"}
        ][:3],
    }
    if at_venue is not None:
        side["at_venue"] = {"venue": venue} | {
            key: at_venue[key]
            for key in ("played", "record", "goals_for_pg", "goals_against_pg", "clean_sheets")
        }
    return side


def _meetings(
    conn: Any,
    season: str,
    club: ClubRecord,
    opponent: ClubRecord,
    fixtures: list[dict[str, Any]],
) -> dict[str, Any]:
    current = [
        {"season": season, **match}
        for match in team_matches(fixtures, club.team_id)
        if match["opp"] == opponent.short_name
    ]
    past = [
        {
            "season": row["season_id"],
            "gw": int(row["round"]) if row["round"] is not None else None,
            "home": bool(row["was_home"]),
            "score": score_text(row["goals_for"], row["goals_against"]),
            "result": result_letter(row["goals_for"], row["goals_against"]),
            "goals_for": int(row["goals_for"]),
            "goals_against": int(row["goals_against"]),
        }
        for row in past_meetings(conn, club.code, opponent.code)
    ]
    games = current + past
    summary = form_line(games)
    return {
        "from_side_of": club.short_name,
        "played": summary["played"],
        "record": summary["record"],
        "goals_for": summary["goals_for"],
        "goals_against": summary["goals_against"],
        "last": [
            {key: game[key] for key in ("season", "gw", "home", "score")} for game in games[:4]
        ],
    }


analyse_matchup = BoundTool(
    name="analyse_matchup",
    description=(
        "Preview of one fixture: both clubs' league position, attack and defence ranks, season and "
        "last-5 form, record at this venue, xG and xGA per game, three players to watch each, and "
        "recent head-to-head. Leave opponent null for the club's next fixture."
    ),
    args_model=MatchupArgs,
    handler=_matchup_run,
    result_token_cap=2400,
)

