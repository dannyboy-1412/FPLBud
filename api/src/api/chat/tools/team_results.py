"""Finished current-season results for one club. Upcoming fixtures stay on get_fixtures."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.tools.common import ok
from api.chat.tools.reading import lookup_as_of
from fplcore.chat.clubs import ClubRecord, resolve_club
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import finished_team_fixtures, fixture_refresh_at
from fplcore.stats.team_results import summarise_results


class TeamResultArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team: str = Field(min_length=2, max_length=40)
    venue: Literal["home", "away", "all"] = "all"
    last_n: int = Field(default=3, ge=1, le=10)


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = TeamResultArgs.model_validate(args.model_dump())
    try:
        season = ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    clubs = _clubs(conn, season)
    found = resolve_club(parsed.team, clubs)
    if not found:
        return failure(
            "NOT_FOUND",
            "No club matched that name.",
            hint="Use the club name or short code, such as Newcastle or NEW.",
        )
    if len(found) > 1:
        return failure(
            "TEAM_AMBIGUOUS",
            "That name matches more than one club.",
            hint="Ask which club.",
            candidates=[
                {"team_id": club.team_id, "name": club.name, "team": club.short_name} for club in found
            ],
        )
    club = found[0]
    rows, in_progress = finished_team_fixtures(conn, season, club.team_id, parsed.venue)
    record = summarise_results(
        rows,
        team_id=club.team_id,
        name=club.name,
        short_name=club.short_name,
        venue=parsed.venue,
        last_n=parsed.last_n,
    )
    return ok(
        record,
        as_of=_as_of(conn),
        data_version=ctx.data_version,
        notes=_notes(record, parsed.venue, in_progress),
    )


def _clubs(conn: Any, season: str) -> list[ClubRecord]:
    rows = conn.execute(
        "select id, name, short_name from teams where season_id = %s order by id",
        [season],
    ).fetchall()
    return [
        ClubRecord(team_id=int(row["id"]), name=str(row["name"]), short_name=str(row["short_name"]))
        for row in rows
    ]


def _as_of(conn: Any) -> str | None:
    refreshed = fixture_refresh_at(conn)
    if isinstance(refreshed, datetime):
        if refreshed.tzinfo is None:
            refreshed = refreshed.replace(tzinfo=UTC)
        return refreshed.astimezone(UTC).isoformat()
    return lookup_as_of(conn)


def _notes(record: dict[str, Any], venue: str, in_progress: int) -> list[str]:
    notes = ["Current season only."]
    available = int(record["available"])
    returned = int(record["returned"])
    requested = int(record["last_n"])
    label = _match_label(venue, available)
    if available == 0:
        notes.append(f"No finished {label} this season.")
    elif returned < requested:
        notes.append(f"{available} finished {label} this season, fewer than the {requested} requested.")
    if in_progress:
        notes.append("A match still in progress is not included.")
    return notes


def _match_label(venue: str, count: int) -> str:
    single = {"home": "home match", "away": "away match", "all": "match"}[venue]
    if count == 1:
        return single
    return single.replace("match", "matches")


get_team_results = BoundTool(
    name="get_team_results",
    description=(
        "Finished current-season matches for one club. venue is home, away, or all. last_n is 1 to 10. "
        "Returns the matches, the W-D-L record, goals, and clean sheets. "
        "This is the club, not one player's points, and it is not the upcoming fixture list."
    ),
    args_model=TeamResultArgs,
    handler=_run,
)
