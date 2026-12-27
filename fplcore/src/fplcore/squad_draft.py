"""A whole new squad for a Wildcard or a Free Hit: the best legal 15 for the money.

A transfer search starts from the squad a manager has. This starts from nothing, so a player already owned gets
in only if he is worth his place.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

import pulp

from fplcore.constants import SQUAD_MAX_PLAY, SQUAD_MIN_PLAY, SQUAD_SELECT
from fplcore.projections import SquadOption
from fplcore.squad_value import Lineup, best_lineup

TEAM_LIMIT = 3
# A gameweek further away counts for less, because more can change before it.
DECAY = 0.9
# What a bench player is worth beside a starter. Low, so the money goes on the eleven.
BENCH_SHARE = 0.15
# A player is left out when this many in his position are no dearer and rate at least as high.
_RIVALS = 12
_TIME_LIMIT_S = 8


@dataclass(frozen=True)
class Draft:
    """Fifteen players, and the lineup for the first gameweek they are picked for."""

    players: tuple[SquadOption, ...]
    lineup: Lineup
    cost: int


def _worth(player: SquadOption, weeks: range) -> float:
    return sum(DECAY**at * float(player.proj[week]) for at, week in enumerate(weeks) if week < len(player.proj))


def _shortlist(players: Sequence[SquadOption], worth: dict[int, float], keep: Collection[int]) -> list[SquadOption]:
    """Drop players that many others beat on both price and rating. Cheap players stay, to pay for the rest."""
    kept: list[SquadOption] = []
    for position in SQUAD_SELECT:
        group = sorted(
            (player for player in players if player.position_id == position),
            key=lambda player: (-worth[player.id], player.cost, player.id),
        )
        costs: list[int] = []
        for player in group:
            if player.id in keep or sum(cost <= player.cost for cost in costs) < _RIVALS:
                kept.append(player)
            costs.append(player.cost)
    return kept


def draft_squad(
    players: Sequence[SquadOption], *, budget: int, weeks: range, keep: Collection[int] = ()
) -> Draft | None:
    """The best 15 over `weeks`, given as places in each player's ratings. None when no legal squad fits.

    `keep` holds players who must be in it. A player's `cost` is what he takes out of the budget.
    """
    worth = {player.id: _worth(player, weeks) for player in players}
    pool = _shortlist(players, worth, keep)
    if not set(keep) <= {player.id for player in pool}:
        return None
    problem = pulp.LpProblem("draft", pulp.LpMaximize)
    owned = {player.id: pulp.LpVariable(f"x_{player.id}", cat="Binary") for player in pool}
    starts = {player.id: pulp.LpVariable(f"s_{player.id}", cat="Binary") for player in pool}
    leads = {player.id: pulp.LpVariable(f"c_{player.id}", cat="Binary") for player in pool}
    problem += pulp.lpSum(
        worth[player.id]
        * (BENCH_SHARE * owned[player.id] + (1 - BENCH_SHARE) * starts[player.id] + leads[player.id])
        for player in pool
    )
    problem += pulp.lpSum(player.cost * owned[player.id] for player in pool) <= budget
    problem += pulp.lpSum(starts.values()) == 11
    problem += pulp.lpSum(leads.values()) == 1
    for player in pool:
        problem += starts[player.id] <= owned[player.id]
        problem += leads[player.id] <= starts[player.id]
        if player.id in keep:
            problem += owned[player.id] == 1
    for position, count in SQUAD_SELECT.items():
        ids = [player.id for player in pool if player.position_id == position]
        problem += pulp.lpSum(owned[i] for i in ids) == count
        problem += pulp.lpSum(starts[i] for i in ids) >= SQUAD_MIN_PLAY[position]
        problem += pulp.lpSum(starts[i] for i in ids) <= SQUAD_MAX_PLAY[position]
    for club in {player.team_id for player in pool}:
        problem += pulp.lpSum(owned[player.id] for player in pool if player.team_id == club) <= TEAM_LIMIT
    problem.solve(pulp.PULP_CBC_CMD(msg=False, timeLimit=_TIME_LIMIT_S, options=["ratio", "0.002"]))
    chosen = tuple(player for player in pool if (owned[player.id].value() or 0) > 0.5)
    cost = sum(player.cost for player in chosen)
    counts = {position: sum(player.position_id == position for player in chosen) for position in SQUAD_SELECT}
    # Out of time, the solver can stop with nothing, or with something that breaks a rule.
    if counts != SQUAD_SELECT or cost > budget:
        return None
    if max(sum(player.team_id == other.team_id for other in chosen) for player in chosen) > TEAM_LIMIT:
        return None
    ordered = tuple(sorted(chosen, key=lambda player: (player.position_id, -worth[player.id], player.id)))
    return Draft(ordered, best_lineup(ordered, weeks.start), cost)
