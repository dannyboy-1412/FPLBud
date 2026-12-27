"""Points while a gameweek is being played, from FPL's live feed.

These are points already scored, not a forecast. FPL adds bonus only when a match ends, so until then
it is worked out here from the bonus points system, by FPL's own rule for ties.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from fplcore.models import LiveFixture, LiveStats, PicksPayload

State = Literal["to_play", "playing", "finished", "no_match"]

_BONUS_BY_PLACE = {1: 3, 2: 2, 3: 1}
_EVENTS = ("goals_scored", "assists", "clean_sheets", "saves", "bonus", "yellow_cards", "red_cards")


def match_state(fixture: LiveFixture) -> State:
    if fixture.finished or fixture.finished_provisional:
        return "finished"
    return "playing" if fixture.started else "to_play"


def provisional_bonus(fixture: LiveFixture) -> dict[int, int]:
    """Bonus as it stands. Empty before kick-off, and once FPL has put it into the points itself."""
    stats = {stat.identifier: [*stat.h, *stat.a] for stat in fixture.stats}
    if not fixture.started or stats.get("bonus"):
        return {}
    scores = [(row.element, row.value) for row in stats.get("bps", []) if row.value > 0]
    found: dict[int, int] = {}
    for element, value in scores:
        # Tied players share the higher place, and the places they used up are not given out.
        place = 1 + sum(1 for _, other in scores if other > value)
        if place in _BONUS_BY_PLACE:
            found[element] = _BONUS_BY_PLACE[place]
    return found


def team_state(team_id: int, fixtures: Sequence[LiveFixture]) -> State:
    """Where a club is in its gameweek. With two matches it is only finished after the second."""
    states = [match_state(row) for row in fixtures if team_id in (row.team_h, row.team_a)]
    if not states:
        return "no_match"
    if "playing" in states:
        return "playing"
    return "to_play" if "to_play" in states else "finished"


def match_rows(fixtures: Sequence[LiveFixture], teams: Mapping[int, str]) -> list[dict[str, Any]]:
    rows = []
    for fixture in fixtures:
        state = match_state(fixture)
        row: dict[str, Any] = {
            "home": teams.get(fixture.team_h, "?"),
            "away": teams.get(fixture.team_a, "?"),
            "state": state,
        }
        if fixture.team_h_score is not None and fixture.team_a_score is not None:
            row["score"] = f"{fixture.team_h_score}-{fixture.team_a_score}"
            # The same result as the away side would say it, so "lost 0-2" can be quoted.
            row["for_away_side"] = {"score": f"{fixture.team_a_score}-{fixture.team_h_score}"}
        if state == "playing":
            row["minute"] = fixture.minutes
        elif state == "to_play" and fixture.kickoff_time is not None:
            row["kickoff_utc"] = fixture.kickoff_time.isoformat()
        rows.append(row)
    return rows


def player_row(
    player: Mapping[str, Any],
    stats: LiveStats | None,
    fixtures: Sequence[LiveFixture],
    bonus: Mapping[int, int],
) -> dict[str, Any]:
    player_id = int(player["id"])
    live = stats or LiveStats()
    row: dict[str, Any] = {
        "id": player_id,
        "name": player["web_name"],
        "team": player["team_short"],
        "state": team_state(int(player["team_id"]), fixtures),
        "minutes": live.minutes,
        "points": live.total_points + bonus.get(player_id, 0),
    }
    if bonus.get(player_id):
        row["includes_provisional_bonus"] = bonus[player_id]
    row.update({key: value for key in _EVENTS if (value := getattr(live, key))})
    return row


def squad_live(picks: PicksPayload, rows: Mapping[int, dict[str, Any]], *, confirmed: bool) -> dict[str, Any]:
    """The manager's gameweek so far. `rows` holds a player_row for every pick."""
    starters: list[dict[str, Any]] = []
    bench: list[dict[str, Any]] = []
    total = 0
    for pick in sorted(picks.picks, key=lambda item: item.position):
        row = dict(rows[pick.element])
        if pick.is_captain:
            row["captain"] = True
        if pick.is_vice_captain:
            row["vice"] = True
        if pick.multiplier > 1:
            row["counts_as"] = row["points"] * pick.multiplier
        total += row["points"] * pick.multiplier
        (starters if pick.multiplier > 0 else bench).append(row)
    hit = picks.entry_history.event_transfers_cost
    if confirmed and picks.entry_history.points is not None:
        total = picks.entry_history.points
    data: dict[str, Any] = {
        "points": total,
        "transfer_cost": hit,
        "points_after_transfer_cost": total - hit,
        "chip": picks.active_chip,
        "still_to_play": sum(1 for row in starters if row["state"] == "to_play"),
        "playing_now": sum(1 for row in starters if row["state"] == "playing"),
        "starters": starters,
        "bench": bench,
    }
    missed = [row["name"] for row in starters if row["state"] == "finished" and row["minutes"] == 0]
    if missed and not confirmed:
        data["did_not_play"] = missed
    return data
