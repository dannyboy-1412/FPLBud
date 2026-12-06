"""W-D-L summary for one club. The model quotes this instead of adding the scores."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def summarise_results(
    rows: list[dict[str, Any]],
    *,
    team_id: int,
    name: str,
    short_name: str,
    venue: str,
    last_n: int,
) -> dict[str, Any]:
    """Newest finished matches first. `rows` is every finished match for the filter."""
    ordered = sorted(rows, key=_sort_key, reverse=True)
    chosen = ordered[:last_n]
    wins = draws = losses = goals_for = goals_against = clean_sheets = 0
    matches: list[dict[str, Any]] = []
    for row in chosen:
        scored_for = int(row["goals_for"])
        scored_against = int(row["goals_against"])
        if scored_for > scored_against:
            outcome = "W"
            wins += 1
        elif scored_for == scored_against:
            outcome = "D"
            draws += 1
        else:
            outcome = "L"
            losses += 1
        goals_for += scored_for
        goals_against += scored_against
        if scored_against == 0:
            clean_sheets += 1
        home_score = int(row["home_score"])
        away_score = int(row["away_score"])
        matches.append(
            {
                "fixture_id": int(row["fixture_id"]),
                "gw": int(row["gw"]) if row.get("gw") is not None else None,
                "kickoff": _day(row.get("kickoff_time")),
                "opponent": row["opponent"],
                "name": row["opponent_name"],
                "venue": row["venue"],
                "goals_for": scored_for,
                "goals_against": scored_against,
                "score": f"{scored_for}-{scored_against}",
                "scoreline": f"{home_score}-{away_score}",
                "result": outcome,
            }
        )
    played = len(matches)
    return {
        "team_id": team_id,
        "name": name,
        "team": short_name,
        "venue": venue,
        "last_n": last_n,
        "available": len(rows),
        "returned": played,
        "summary": {
            "played": played,
            "wins": wins,
            "draws": draws,
            "losses": losses,
            "goals_for": goals_for,
            "goals_against": goals_against,
            "clean_sheets": clean_sheets,
            "record": f"{wins}-{draws}-{losses}",
        },
        "matches": matches,
    }


def _sort_key(row: dict[str, Any]) -> tuple[datetime, int]:
    value = row.get("kickoff_time")
    if isinstance(value, datetime):
        kickoff = value if value.tzinfo else value.replace(tzinfo=UTC)
    else:
        kickoff = datetime.min.replace(tzinfo=UTC)
    return kickoff, int(row["fixture_id"])


def _day(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, str) and value:
        return value[:10]
    return None
