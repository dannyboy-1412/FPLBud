"""Club form, league table and expected-goals lines from finished current-season fixtures."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fplcore.stats.analysis import rate, result_letter, score_text

Venue = Literal["home", "away", "all"]
TableSort = Literal["table", "attack", "defence", "xg", "xga", "clean_sheets", "form"]


def _kicked(row: dict[str, Any]) -> tuple[datetime, int]:
    kickoff = row.get("kickoff_time")
    if not isinstance(kickoff, datetime):
        kickoff = datetime.min.replace(tzinfo=UTC)
    elif kickoff.tzinfo is None:
        kickoff = kickoff.replace(tzinfo=UTC)
    return kickoff, int(row.get("id") or 0)


def team_matches(fixtures: list[dict[str, Any]], team_id: int, venue: Venue = "all") -> list[dict[str, Any]]:
    """One club's finished matches, newest first, scored from that club's side."""
    rows = []
    for row in sorted(fixtures, key=_kicked, reverse=True):
        home = int(row["team_h"]) == team_id
        away = int(row["team_a"]) == team_id
        if not (home or away) or (venue == "home" and not home) or (venue == "away" and not away):
            continue
        gf = row["team_h_score"] if home else row["team_a_score"]
        ga = row["team_a_score"] if home else row["team_h_score"]
        rows.append(
            {
                "gw": int(row["event"]) if row.get("event") is not None else None,
                "opp": row["away_short"] if home else row["home_short"],
                "home": home,
                "score": score_text(gf, ga),
                "result": result_letter(gf, ga),
                "goals_for": int(gf),
                "goals_against": int(ga),
            }
        )
    return rows


def form_line(matches: list[dict[str, Any]]) -> dict[str, Any]:
    """W-D-L, goals and clean sheets over the given matches."""
    played = len(matches)
    wins = sum(1 for match in matches if match["result"] == "W")
    draws = sum(1 for match in matches if match["result"] == "D")
    losses = played - wins - draws
    gf = sum(int(match["goals_for"]) for match in matches)
    ga = sum(int(match["goals_against"]) for match in matches)
    clean = sum(1 for match in matches if int(match["goals_against"]) == 0)
    blanks = sum(1 for match in matches if int(match["goals_for"]) == 0)
    return {
        "played": played,
        "record": f"{wins}-{draws}-{losses}",
        "points": 3 * wins + draws,
        "goals_for": gf,
        "goals_against": ga,
        "goals_for_pg": round(gf / played, 2) if played else None,
        "goals_against_pg": round(ga / played, 2) if played else None,
        "clean_sheets": clean,
        "clean_sheet_pct": rate(clean, played),
        "failed_to_score": blanks,
    }


def xg_lines(xg_rows: list[dict[str, Any]], *, last_n: int | None = None) -> dict[int, dict[str, Any]]:
    """Expected goals for and against per club, from summed player xG per fixture.

    `xg_rows` hold fixture_id, round, team_id and xg. Only rounds still in the player match window count.
    """
    by_fixture: dict[int, dict[int, tuple[int, float]]] = {}
    for row in xg_rows:
        by_fixture.setdefault(int(row["fixture_id"]), {})[int(row["team_id"])] = (
            int(row["round"]),
            float(row["xg"] or 0),
        )
    per_team: dict[int, list[tuple[int, float, float]]] = {}
    for sides in by_fixture.values():
        if len(sides) != 2:
            continue
        (team_a, (round_a, xg_a)), (team_b, (_, xg_b)) = sides.items()
        per_team.setdefault(team_a, []).append((round_a, xg_a, xg_b))
        per_team.setdefault(team_b, []).append((round_a, xg_b, xg_a))
    lines: dict[int, dict[str, Any]] = {}
    for team_id, games in per_team.items():
        games.sort(key=lambda game: game[0], reverse=True)
        window = games[:last_n] if last_n else games
        count = len(window)
        lines[team_id] = {
            "xg_matches": count,
            "xg_pg": round(sum(game[1] for game in window) / count, 2),
            "xga_pg": round(sum(game[2] for game in window) / count, 2),
        }
    return lines


def league_table(
    fixtures: list[dict[str, Any]],
    clubs: dict[int, str],
    *,
    venue: Venue = "all",
    last_n: int | None = None,
    xg: dict[int, dict[str, Any]] | None = None,
    sort: TableSort = "table",
) -> list[dict[str, Any]]:
    """Every club's line, ranked by `sort`. `rank` is the position under that sort."""
    rows = []
    for team_id, short in clubs.items():
        matches = team_matches(fixtures, team_id, venue)
        window = matches[:last_n] if last_n else matches
        line = form_line(window)
        recent = form_line(matches[:5])
        row: dict[str, Any] = {
            "team": short,
            "team_id": team_id,
            **{key: line[key] for key in ("played", "record", "points", "goals_for", "goals_against")},
            "goal_difference": line["goals_for"] - line["goals_against"],
            "goals_for_pg": line["goals_for_pg"],
            "goals_against_pg": line["goals_against_pg"],
            "clean_sheets": line["clean_sheets"],
            "last5": "".join(str(match["result"]) for match in matches[:5]),
            "last5_points": recent["points"],
        }
        if xg and team_id in xg:
            row["xg_pg"] = xg[team_id]["xg_pg"]
            row["xga_pg"] = xg[team_id]["xga_pg"]
        rows.append(row)
    rows.sort(key=lambda row: _sort_key(row, sort))
    for index, row in enumerate(rows, start=1):
        row["rank"] = index
    return rows


def _sort_key(row: dict[str, Any], sort: TableSort) -> tuple[float, ...]:
    def val(key: str, missing: float) -> float:
        value = row.get(key)
        return float(value) if value is not None else missing

    if sort == "attack":
        return (-val("goals_for_pg", -1), -val("xg_pg", -1))
    if sort == "defence":
        return (val("goals_against_pg", 99), val("xga_pg", 99))
    if sort == "xg":
        return (-val("xg_pg", -1), -val("goals_for_pg", -1))
    if sort == "xga":
        return (val("xga_pg", 99), val("goals_against_pg", 99))
    if sort == "clean_sheets":
        return (-val("clean_sheets", 0), val("goals_against_pg", 99))
    if sort == "form":
        return (-val("last5_points", 0), -val("goal_difference", 0))
    return (-val("points", 0), -val("goal_difference", 0), -val("goals_for", 0))


def rank_of(table: list[dict[str, Any]], team_id: int) -> int | None:
    return next((int(row["rank"]) for row in table if int(row["team_id"]) == team_id), None)
