"""The XI, armband and bench worth most this gameweek, and why it beats the lineup as it stands."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import exp
from typing import Any

from fplcore.constants import POSITION_SHORT, SQUAD_MAX_PLAY, SQUAD_MIN_PLAY, SQUAD_SELECT
from fplcore.current_team import CurrentPick
from fplcore.models import Element
from fplcore.player_case import CaseBook, PlayerCase, clean_sheet_chance
from fplcore.projections import SquadOption
from fplcore.reasons import fixture_list, joined, points_text, reasons_for, warnings_for
from fplcore.squad_value import best_lineup

LINEUP_SUMMARY = "Starting 11 from projected points for this gameweek."
SUMMARY_LIMIT = 400
# Bumped when XI rules or the stored shape change, so a stored lineup is rebuilt.
LINEUP_RULES_VERSION = 4
CAPTAINS_SHOWN = 3
# A gap this small between a starter and a substitute could go either way.
CLOSE_CALL = 0.4


def lineup_cache_hash(player_ids: list[int], weights: dict[str, Any]) -> str:
    """Which question a stored XI answers. `inputs_hash` says whether the answer is still current."""
    body = {
        "players": sorted(int(player_id) for player_id in player_ids),
        "weights": weights or {},
        "rules": LINEUP_RULES_VERSION,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


class LineupRejected(ValueError):
    """A lineup that breaks FPL squad rules."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__("; ".join(reasons))


@dataclass(frozen=True)
class SuggestedLineup:
    starters: list[int]
    bench: list[int]
    captain_id: int
    vice_id: int
    summary: str
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "starters": list(self.starters),
            "bench": list(self.bench),
            "captain_id": self.captain_id,
            "vice_id": self.vice_id,
            "summary": self.summary,
            "source": self.source,
        }


def _id_list(value: Any, label: str, reasons: list[str]) -> list[int]:
    if not isinstance(value, list):
        reasons.append(f"{label} must be a list of player ids")
        return []
    ids: list[int] = []
    for item in value:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            reasons.append(f"{label} contains a non-numeric id")
    return ids


def _required_id(payload: dict[str, Any], key: str, reasons: list[str]) -> int | None:
    try:
        return int(payload[key])
    except (KeyError, TypeError, ValueError):
        reasons.append(f"{key} must be a player id")
        return None


def validate_lineup(
    payload: dict[str, Any],
    positions: dict[int, int],
    *,
    source: str = "projection",
) -> SuggestedLineup:
    """Reject a lineup that is not a legal partition of this 15-man squad."""
    reasons: list[str] = []
    starters = _id_list(payload.get("starters"), "starters", reasons)
    bench = _id_list(payload.get("bench"), "bench", reasons)
    captain_id = _required_id(payload, "captain_id", reasons)
    vice_id = _required_id(payload, "vice_id", reasons)
    squad_ids = set(positions)
    starter_ids = set(starters)
    bench_ids = set(bench)

    if len(starters) != 11 or len(starter_ids) != 11:
        reasons.append("starters must be 11 different players")
    if len(bench) != 4 or len(bench_ids) != 4:
        reasons.append("bench must be 4 different players")
    if starter_ids & bench_ids:
        reasons.append("a player cannot start and sit on the bench")
    if (starter_ids | bench_ids) - squad_ids:
        reasons.append("lineup includes a player outside the squad")
    if squad_ids - (starter_ids | bench_ids):
        reasons.append("lineup must use every squad player")

    counts = {pos: 0 for pos in SQUAD_MIN_PLAY}
    for player_id in starter_ids & squad_ids:
        counts[positions[player_id]] = counts.get(positions[player_id], 0) + 1
    for pos, minimum in SQUAD_MIN_PLAY.items():
        if counts.get(pos, 0) < minimum:
            reasons.append(f"not enough {POSITION_SHORT.get(pos, str(pos))} starters")
    for pos, maximum in SQUAD_MAX_PLAY.items():
        if counts.get(pos, 0) > maximum:
            reasons.append(f"too many {POSITION_SHORT.get(pos, str(pos))} starters")

    if captain_id is not None and captain_id not in starter_ids:
        reasons.append("captain must start")
    if vice_id is not None and vice_id not in starter_ids:
        reasons.append("vice must start")
    if captain_id is not None and captain_id == vice_id:
        reasons.append("captain and vice must be different players")
    if bench and any(positions.get(player_id) == 1 for player_id in bench_ids) and positions.get(bench[0]) != 1:
        reasons.append("bench goalkeeper must be first")

    if reasons or captain_id is None or vice_id is None:
        raise LineupRejected(reasons or ["lineup is incomplete"])

    summary = payload.get("summary") or ""
    if not isinstance(summary, str):
        summary = ""
    summary = " ".join(summary.split())
    if len(summary) > SUMMARY_LIMIT:
        summary = summary[:SUMMARY_LIMIT].rstrip()
    if not summary:
        summary = "Suggested starting 11 for the next gameweek."
    return SuggestedLineup(
        starters=starters,
        bench=bench,
        captain_id=captain_id,
        vice_id=vice_id,
        summary=summary,
        source=source,
    )


def lineup_from_projections(players: Sequence[SquadOption]) -> SuggestedLineup:
    """The XI with the most projected points, with the captain and vice next in line."""
    best = best_lineup(players)
    return SuggestedLineup(
        starters=list(best.starters),
        bench=list(best.bench),
        captain_id=best.captain_id,
        vice_id=best.vice_id,
        summary=LINEUP_SUMMARY,
        source="projection",
    )


@dataclass(frozen=True)
class _Current:
    starters: tuple[int, ...]
    bench: tuple[int, ...]
    captain_id: int | None
    vice_id: int | None


def _current(squad_players: Sequence[Mapping[str, Any]]) -> _Current:
    ordered = sorted(squad_players, key=lambda player: int(player.get("squad_position") or 0))
    ids = [int(player["element"]) for player in ordered]

    def armband(key: str) -> int | None:
        return next((int(player["element"]) for player in ordered if player.get(key)), None)

    return _Current(tuple(ids[:11]), tuple(ids[11:]), armband("is_captain"), armband("is_vice_captain"))


def advise_lineup(
    players: Sequence[SquadOption], squad_players: Sequence[Mapping[str, Any]], book: CaseBook
) -> dict[str, Any]:
    """The suggested XI as the page shows it, set against the lineup the manager has now."""
    lineup = lineup_from_projections(players)
    current = _current(squad_players)
    points = {player.id: float(player.proj[0]) if player.proj else 0.0 for player in players}
    best = sum(points[i] for i in lineup.starters) + points[lineup.captain_id]
    now = sum(points.get(i, 0.0) for i in current.starters) + points.get(current.captain_id or 0, 0.0)
    changes = _changes(lineup, current, points, book)
    new_captain = lineup.captain_id != current.captain_id
    return {
        **lineup.to_dict(),
        "gameweek": book.data.gameweeks[0],
        "summary": _summary(changes, new_captain, best - now, book[lineup.captain_id].name),
        "points": round(best, 2),
        "current_points": round(now, 2),
        "gain": round(best - now, 2),
        "changes": changes,
        "captain": _captain(lineup, current, points, book),
        "close_calls": _close_calls(lineup, points, book),
        "bench_notes": _bench_notes(lineup, players, points),
        "matches_current": _same_team(lineup, current),
        "players": {str(player.id): book[player.id].card() for player in players},
    }


def _same_team(lineup: SuggestedLineup, current: _Current) -> bool:
    return (
        set(lineup.starters) == set(current.starters)
        and tuple(lineup.bench) == current.bench
        and lineup.captain_id == current.captain_id
        and lineup.vice_id == current.vice_id
    )


def _summary(changes: list[dict[str, Any]], new_captain: bool, gain: float, captain: str) -> str:
    if not changes and not new_captain:
        return "Your 11 and captain are already the best your squad has this week."
    parts = []
    if changes:
        parts.append(f"start {joined([change['in_name'] for change in changes])}")
    if new_captain:
        parts.append(f"make {captain} your captain")
    text = ", then ".join(parts)
    return f"{text[0].upper()}{text[1:]}. That is worth {points_text(gain)} this week."


def _changes(
    lineup: SuggestedLineup, current: _Current, points: Mapping[int, float], book: CaseBook
) -> list[dict[str, Any]]:
    """Each bench player to start, paired with the starter who makes way."""
    ins = sorted(set(lineup.starters) - set(current.starters), key=lambda i: (-points[i], i))
    outs = sorted(set(current.starters) - set(lineup.starters), key=lambda i: (points[i], i))
    pairs: list[tuple[int, int]] = []
    for same_position in (True, False):
        for into in list(ins):
            position = book[into].option.position_id
            out = next((i for i in outs if not same_position or book[i].option.position_id == position), None)
            if out is not None:
                pairs.append((out, into))
                ins.remove(into)
                outs.remove(out)
    pairs.sort(key=lambda pair: points[pair[0]] - points[pair[1]])
    return [
        {
            "out_id": out,
            "in_id": into,
            "out_name": book[out].name,
            "in_name": book[into].name,
            "gain": round(points[into] - points[out], 2),
            "reasons": [reason.to_dict() for reason in reasons_for(book[out], book[into], 1)],
            "warnings": [warning.to_dict() for warning in warnings_for(book[out], book[into], 1)],
        }
        for out, into in pairs
    ]


def _captain(
    lineup: SuggestedLineup, current: _Current, points: Mapping[int, float], book: CaseBook
) -> list[dict[str, Any]]:
    ranked = sorted(lineup.starters, key=lambda i: (i != lineup.captain_id, i != lineup.vice_id, -points[i], i))
    shown = ranked[:CAPTAINS_SHOWN]
    if current.captain_id in lineup.starters and current.captain_id not in shown:
        shown.append(current.captain_id)
    return [
        {
            "id": player_id,
            "name": book[player_id].name,
            "points": round(points[player_id], 2),
            "is_current": player_id == current.captain_id,
            "note": _captain_note(book[player_id]),
        }
        for player_id in shown
    ]


def _captain_note(player: PlayerCase) -> str:
    fixtures = player.matches(1)
    parts = [f"Plays {fixture_list(fixtures)}."] if fixtures else ["No match this week."]
    goals, assists = player.source("goals", 1), player.source("assists", 1)
    if player.option.position_id > 2 and goals + assists > 0:
        parts.append(f"{goals + assists:.1f} of the points come from goals and assists.")
    elif fixtures:
        parts.append(f"{round(100 * clean_sheet_chance(fixtures))}% chance of a clean sheet.")
    if player.takes_penalties:
        parts.append("Takes penalties.")
    if player.chance is not None and player.chance < 100:
        parts.append(f"Only {player.chance}% to play.")
    return " ".join(parts)


def _close_calls(lineup: SuggestedLineup, points: Mapping[int, float], book: CaseBook) -> list[dict[str, Any]]:
    """Substitutes who would start on another day, against the weakest starter they could replace."""
    counts: dict[int, int] = {}
    for player_id in lineup.starters:
        position = book[player_id].option.position_id
        counts[position] = counts.get(position, 0) + 1
    found: list[dict[str, Any]] = []
    for sub in lineup.bench:
        position = book[sub].option.position_id
        replaceable = [
            starter
            for starter in lineup.starters
            if (theirs := book[starter].option.position_id) == position
            or (position != 1 and theirs != 1 and counts[theirs] > SQUAD_MIN_PLAY[theirs])
        ]
        starter = min(replaceable, key=lambda i: (points[i], i))
        gap = points[starter] - points[sub]
        if gap < CLOSE_CALL and points[sub] > 0:
            found.append({"starter_id": starter, "bench_id": sub, "gap": round(gap, 2)})
    return sorted(found, key=lambda call: call["gap"])[:2]


def _bench_notes(
    lineup: SuggestedLineup, players: Sequence[SquadOption], points: Mapping[int, float]
) -> list[dict[str, Any]]:
    """How likely each substitute is to be needed, in the order they come on."""
    odds = {
        player.id: (player.appear[0] if player.appear else float(points[player.id] > 0)) for player in players
    }
    outfield = [i for i in lineup.starters if next(p for p in players if p.id == i).position_id != 1]
    keeper = next(i for i in lineup.starters if i not in outfield)
    absent = sum(1.0 - odds[i] for i in outfield)
    none = exp(-absent)
    first = 1.0 - none
    second = first - none * absent
    needed = [1.0 - odds[keeper], first, second, second - none * absent**2 / 2.0]
    return [
        {"id": player_id, "points": round(points[player_id], 2), "needed": round(max(chance, 0.0), 2)}
        for player_id, chance in zip(lineup.bench, needed, strict=True)
    ]


def check_picks(picks: list[CurrentPick], players: dict[int, Element]) -> None:
    """Raise LineupRejected unless these are 15 real players in a legal lineup.

    The three-per-club limit is left out: a real transfer can move a player into a club you already have three from.
    """
    ordered = sorted(picks, key=lambda pick: pick.position)
    if [pick.position for pick in ordered] != list(range(1, 16)):
        raise LineupRejected(["every position from 1 to 15 must be filled once"])
    if any(pick.element not in players for pick in ordered):
        raise LineupRejected(["squad includes a player who is not in the game"])
    positions = {pick.element: players[pick.element].element_type for pick in ordered}
    counts = {position: list(positions.values()).count(position) for position in SQUAD_SELECT}
    if counts != SQUAD_SELECT:
        raise LineupRejected(["squad must be 2 goalkeepers, 5 defenders, 5 midfielders and 3 forwards"])
    captains = [pick.element for pick in ordered if pick.is_captain]
    vices = [pick.element for pick in ordered if pick.is_vice_captain]
    if len(captains) != 1 or len(vices) != 1:
        raise LineupRejected(["choose one captain and one vice-captain"])
    validate_lineup(
        {
            "starters": [pick.element for pick in ordered[:11]],
            "bench": [pick.element for pick in ordered[11:]],
            "captain_id": captains[0],
            "vice_id": vices[0],
        },
        positions,
        source="manual",
    )
