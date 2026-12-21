"""History against one opponent: a player's matches, or two clubs' meetings, across seasons."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.chat.tools.clubs import any_club, one_club, season_clubs
from api.chat.tools.common import ok
from api.chat.tools.reading import lookup_as_of
from fplcore.chat.clubs import ClubRecord
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.db.history_repo import loaded_past_seasons, past_meetings, past_player_matches
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import player_season_matches
from fplcore.stats.analysis import appearance_summary, result_letter, score_text
from fplcore.stats.teams import form_line

MATCH_CAP = 12


class HeadToHeadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opponent: str = Field(min_length=2, max_length=40)
    player_id: int | None = None
    team: str | None = Field(default=None, min_length=2, max_length=40)

    @model_validator(mode="after")
    def one_subject(self) -> HeadToHeadArgs:
        if (self.player_id is None) == (self.team is None):
            raise ValueError("Give exactly one of player_id or team.")
        return self


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = HeadToHeadArgs.model_validate(args.model_dump())
    try:
        season = ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    clubs = season_clubs(conn, season)
    opponent = any_club(conn, parsed.opponent, clubs)
    if not isinstance(opponent, ClubRecord):
        return opponent
    seasons = sorted(loaded_past_seasons(conn), reverse=True)
    notes = [_coverage_note(season, seasons)]
    if parsed.player_id is not None:
        data = _player_h2h(conn, season, parsed.player_id, opponent)
    else:
        assert parsed.team is not None
        club = one_club(parsed.team, clubs)
        if not isinstance(club, ClubRecord):
            return club
        if club.code == opponent.code:
            return failure("INVALID_ARGUMENT", "A club cannot play itself.", hint="Name two different clubs.")
        data = _club_h2h(conn, season, club, opponent)
    if isinstance(data, ToolResult):
        return data
    if len(data["matches"]) > MATCH_CAP:
        data["matches"] = data["matches"][:MATCH_CAP]
        notes.append(f"Match list shows the latest {MATCH_CAP}. Totals cover every meeting.")
    if not data["matches"]:
        notes.append("No meetings on record in the seasons covered.")
    return ok(data, as_of=lookup_as_of(conn), data_version=ctx.data_version, notes=notes)


def _coverage_note(season: str, past: list[str]) -> str:
    if not past:
        return f"Only {season} is loaded; earlier seasons are not available yet."
    return f"Covers {season} and {', '.join(past)} Premier League matches only. Cups are not included."


def _player_h2h(conn: Any, season: str, player_id: int, opponent: ClubRecord) -> dict[str, Any] | ToolResult:
    player = conn.execute(
        """
        select p.id, p.code, p.web_name, t.short_name as team_short
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.id = %s
        """,
        [season, player_id],
    ).fetchone()
    if player is None:
        return failure("NOT_FOUND", "No player with that id.", hint="Use resolve_players.")
    current = player_season_matches(conn, season, player_id, opponent.team_id) if opponent.team_id else []
    past_all = past_player_matches(conn, int(player["code"]))
    past_vs = [row for row in past_all if int(row["opponent_code"]) == opponent.code]
    season_all = player_season_matches(conn, season, player_id)
    rows = [{**row, "season_id": season} for row in current] + past_vs
    matches = [
        {
            "season": row["season_id"],
            "gw": int(row["round"]),
            "home": bool(row["was_home"]),
            "score": score_text(row.get("goals_for"), row.get("goals_against")),
            "mins": int(row["minutes"]),
            "pts": int(row["total_points"]),
            "g": int(row["goals_scored"]),
            "a": int(row["assists"]),
        }
        for row in rows
        if int(row["minutes"]) > 0
    ]
    versus = appearance_summary(rows)
    overall = appearance_summary([*season_all, *past_all])
    gap = None
    if versus["points_per_app"] is not None and overall["points_per_app"] is not None:
        gap = round(versus["points_per_app"] - overall["points_per_app"], 1)
    return {
        "id": int(player["id"]),
        "name": player["web_name"],
        "team": player["team_short"],
        "opponent": opponent.name,
        "versus": {
            key: versus[key]
            for key in (
                "apps",
                "minutes",
                "points",
                "points_per_app",
                "goals",
                "assists",
                "clean_sheets",
                "bonus",
                "return_rate_pct",
                "hauls_10_plus",
            )
        },
        "all_opponents_points_per_app": overall["points_per_app"],
        "versus_minus_usual_ppg": gap,
        "matches": matches,
    }


def _club_h2h(conn: Any, season: str, club: ClubRecord, opponent: ClubRecord) -> dict[str, Any]:
    current = _current_meetings(conn, season, club, opponent) if opponent.team_id else []
    past = past_meetings(conn, club.code, opponent.code)
    rows = current + past
    matches = [
        {
            "season": row["season_id"],
            "gw": int(row["round"]) if row.get("round") is not None else None,
            "home": bool(row["was_home"]),
            "score": score_text(row["goals_for"], row["goals_against"]),
            "result": result_letter(row["goals_for"], row["goals_against"]),
            "goals_for": int(row["goals_for"]),
            "goals_against": int(row["goals_against"]),
        }
        for row in rows
    ]
    summary = form_line(matches)
    home_games = [match for match in matches if match["home"]]
    at_home = form_line(home_games)["record"] if home_games else None
    upcoming = _next_meeting(conn, season, club, opponent) if opponent.team_id else None
    for match in matches:
        match.pop("goals_for")
        match.pop("goals_against")
    return {
        "team": club.name,
        "opponent": opponent.name,
        "summary": {
            key: summary[key]
            for key in ("played", "record", "goals_for", "goals_against", "clean_sheets", "failed_to_score")
        },
        "home_record": at_home,
        "next_meeting": upcoming,
        "matches": matches,
    }


def _current_meetings(conn: Any, season: str, club: ClubRecord, opponent: ClubRecord) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select f.event as round, f.kickoff_time, f.team_h = %s as was_home,
               case when f.team_h = %s then f.team_h_score else f.team_a_score end as goals_for,
               case when f.team_h = %s then f.team_a_score else f.team_h_score end as goals_against
          from fixtures f
         where f.season_id = %s and f.finished = true
           and f.team_h_score is not null and f.team_a_score is not null
           and ((f.team_h = %s and f.team_a = %s) or (f.team_h = %s and f.team_a = %s))
         order by f.kickoff_time desc nulls last
        """,
        [club.team_id] * 3 + [season, club.team_id, opponent.team_id, opponent.team_id, club.team_id],
    )
    return [{**dict(row), "season_id": season} for row in rows]


def _next_meeting(conn: Any, season: str, club: ClubRecord, opponent: ClubRecord) -> dict[str, Any] | None:
    row = conn.execute(
        """
        select f.event, f.team_h = %s as home,
               case when f.team_h = %s then f.team_h_difficulty else f.team_a_difficulty end as fdr
          from fixtures f
         where f.season_id = %s and f.finished = false
           and ((f.team_h = %s and f.team_a = %s) or (f.team_h = %s and f.team_a = %s))
         order by f.event nulls last, f.kickoff_time nulls last
         limit 1
        """,
        [club.team_id, club.team_id, season, club.team_id, opponent.team_id, opponent.team_id, club.team_id],
    ).fetchone()
    if row is None:
        return None
    return {
        "gw": int(row["event"]) if row["event"] is not None else None,
        "home": bool(row["home"]),
        "fdr": int(row["fdr"]),
    }


get_head_to_head = BoundTool(
    name="get_head_to_head",
    description=(
        "History against one opponent across this season and up to four earlier seasons. With "
        "player_id: that player's matches, points, goals and assists against the opponent, compared "
        "with the player's usual points per appearance. With team: the two clubs' meetings, scores and W-D-L. "
        "Give exactly one of player_id or team."
    ),
    args_model=HeadToHeadArgs,
    handler=_run,
    result_token_cap=2000,
)
