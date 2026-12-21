"""Previous seasons from the public FPL archive (github.com/vaastav/Fantasy-Premier-League, MIT).

FPL's own API only returns season totals for earlier seasons. The archive keeps FPL's per-match
rows, so chat can answer how a player or club did against one opponent in past seasons.
Element and team ids are season-specific, so rows are re-keyed by the stable `code`.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any

import httpx

_POSITIONS = {"GK": 1, "GKP": 1, "DEF": 2, "MID": 3, "FWD": 4}


@dataclass
class PastSeason:
    season_id: str
    teams: list[dict[str, Any]] = field(default_factory=list)
    fixtures: list[dict[str, Any]] = field(default_factory=list)
    matches: list[dict[str, Any]] = field(default_factory=list)


def archive_folder(season_id: str) -> str:
    """'2025/26' -> '2025-26'."""
    start, end = season_id.split("/")
    return f"{start}-{end}"


def previous_seasons(current: str, count: int) -> list[str]:
    """The `count` seasons before `current`, newest first. '2026/27', 2 -> ['2025/26', '2024/25']."""
    start = int(current.split("/")[0])
    return [f"{year}/{(year + 1) % 100:02d}" for year in range(start - 1, start - 1 - count, -1)]


def parse_season(
    season_id: str,
    *,
    teams_csv: str,
    fixtures_csv: str,
    players_csv: str,
    merged_gw_csv: str,
) -> PastSeason:
    teams = [_team(season_id, row) for row in _rows(teams_csv)]
    code_by_team = {int(team["team_id"]): int(team["code"]) for team in teams}
    fixtures = [_fixture(season_id, row, code_by_team) for row in _rows(fixtures_csv)]
    sides = {int(row["id"]): (int(row["home_code"]), int(row["away_code"])) for row in fixtures}
    code_by_element = {int(row["id"]): int(row["code"]) for row in _rows(players_csv)}
    matches: dict[tuple[int, int], dict[str, Any]] = {}
    for row in _rows(merged_gw_csv):
        match = _match(season_id, row, code_by_element, sides)
        if match is not None:
            matches[(match["player_code"], match["fixture_id"])] = match
    return PastSeason(season_id=season_id, teams=teams, fixtures=fixtures, matches=list(matches.values()))


async def fetch_season(season_id: str, *, base_url: str, timeout: float = 60) -> PastSeason:
    folder = f"{base_url.rstrip('/')}/{archive_folder(season_id)}"
    async with httpx.AsyncClient(timeout=timeout) as client:
        texts = {}
        for name, path in (
            ("teams_csv", "teams.csv"),
            ("fixtures_csv", "fixtures.csv"),
            ("players_csv", "players_raw.csv"),
            ("merged_gw_csv", "gws/merged_gw.csv"),
        ):
            response = await client.get(f"{folder}/{path}")
            response.raise_for_status()
            texts[name] = response.content.decode("utf-8-sig", errors="replace")
    return parse_season(season_id, **texts)


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def _team(season_id: str, row: dict[str, str]) -> dict[str, Any]:
    return {
        "season_id": season_id,
        "team_id": int(row["id"]),
        "code": int(row["code"]),
        "name": row["name"],
        "short_name": row["short_name"],
    }


def _fixture(season_id: str, row: dict[str, str], code_by_team: dict[int, int]) -> dict[str, Any]:
    return {
        "season_id": season_id,
        "id": int(row["id"]),
        "event": _int_or_none(row.get("event")),
        "kickoff_time": row.get("kickoff_time") or None,
        "home_code": code_by_team[int(row["team_h"])],
        "away_code": code_by_team[int(row["team_a"])],
        "home_score": _int_or_none(row.get("team_h_score")),
        "away_score": _int_or_none(row.get("team_a_score")),
        "home_difficulty": _int_or_none(row.get("team_h_difficulty")),
        "away_difficulty": _int_or_none(row.get("team_a_difficulty")),
    }


def _match(
    season_id: str,
    row: dict[str, str],
    code_by_element: dict[int, int],
    sides: dict[int, tuple[int, int]],
) -> dict[str, Any] | None:
    position = _POSITIONS.get(row.get("position", ""))
    minutes = _int(row.get("minutes"))
    if position is None or minutes <= 0:
        return None
    element = _int(row.get("element"))
    fixture_id = _int(row.get("fixture"))
    code = code_by_element.get(element)
    side = sides.get(fixture_id)
    if code is None or side is None:
        return None
    was_home = row.get("was_home", "").strip().lower() == "true"
    team_code, opponent_code = side if was_home else (side[1], side[0])
    return {
        "season_id": season_id,
        "player_code": code,
        "fixture_id": fixture_id,
        "round": _int(row.get("round") or row.get("GW")),
        "position_id": position,
        "team_code": team_code,
        "opponent_code": opponent_code,
        "was_home": was_home,
        "minutes": minutes,
        "starts": _int(row.get("starts")),
        "total_points": _int(row.get("total_points")),
        "goals_scored": _int(row.get("goals_scored")),
        "assists": _int(row.get("assists")),
        "clean_sheets": _int(row.get("clean_sheets")),
        "goals_conceded": _int(row.get("goals_conceded")),
        "bonus": _int(row.get("bonus")),
        "saves": _int(row.get("saves")),
        "defensive_contribution": _int_or_none(row.get("defensive_contribution")),
        "expected_goals": _float_or_none(row.get("expected_goals")),
        "expected_assists": _float_or_none(row.get("expected_assists")),
        "value": _int(row.get("value")),
    }


def _int(value: str | None) -> int:
    parsed = _int_or_none(value)
    return parsed if parsed is not None else 0


def _int_or_none(value: str | None) -> int | None:
    if value is None or value.strip() == "":
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _float_or_none(value: str | None) -> float | None:
    if value is None or value.strip() == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None
