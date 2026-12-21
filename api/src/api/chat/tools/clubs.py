"""Resolve one club for a chat tool, this season or from the archive of earlier seasons."""

from __future__ import annotations

from typing import Any

from fplcore.chat.clubs import ClubRecord, resolve_club
from fplcore.chat.types import ToolResult, failure
from fplcore.db.history_repo import past_club_names


def season_clubs(conn: Any, season: str) -> list[ClubRecord]:
    rows = conn.execute(
        "select id, code, name, short_name from teams where season_id = %s order by id",
        [season],
    ).fetchall()
    return [
        ClubRecord(
            team_id=int(row["id"]),
            name=str(row["name"]),
            short_name=str(row["short_name"]),
            code=int(row["code"]),
        )
        for row in rows
    ]


def one_club(query: str, clubs: list[ClubRecord]) -> ClubRecord | ToolResult:
    """The single club a name means, or a NOT_FOUND / TEAM_AMBIGUOUS failure."""
    found = resolve_club(query, clubs)
    if not found:
        return failure(
            "NOT_FOUND",
            f"No club matched {query!r}.",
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
    return found[0]


def any_club(conn: Any, query: str, clubs: list[ClubRecord]) -> ClubRecord | ToolResult:
    """Like one_club, but falls back to clubs seen only in earlier seasons (team_id 0)."""
    current = one_club(query, clubs)
    if isinstance(current, ClubRecord) or (current.error and current.error.code != "NOT_FOUND"):
        return current
    known = {club.code for club in clubs}
    past = [
        ClubRecord(team_id=0, name=str(row["name"]), short_name=str(row["short_name"]), code=int(row["code"]))
        for row in past_club_names(conn)
        if int(row["code"]) not in known
    ]
    found = one_club(query, past)
    return found if isinstance(found, ClubRecord) else current
