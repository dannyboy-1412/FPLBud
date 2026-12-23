"""What a 15-man squad is expected to score: the best XI each gameweek, the armband and the bench.

Many squads are scored at once, so a search can compare thousands of transfer sets. Every squad is
15 player rows in position order: two goalkeepers, five defenders, five midfielders, three forwards.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from fplcore.projections import SquadOption

GKP, DEF, MID, FWD = slice(0, 2), slice(2, 7), slice(7, 12), slice(12, 15)
# The first three defenders, two midfielders and one forward always start. Any four of the other
# seven outfielders complete a legal formation.
_SURE = ((DEF, 3), (MID, 2), (FWD, 1))
_FLEX_STARTERS = 4
# After this gameweek the XI is still to be picked, with team news nobody has yet, so a bench player
# is worth more than the odds of an automatic substitution. This much of their points counts.
DEPTH = 0.5
CHUNK = 20_000


@dataclass(frozen=True)
class Lineup:
    """One gameweek's team. The bench is in autosub order with the goalkeeper first."""

    starters: tuple[int, ...]
    bench: tuple[int, ...]
    captain_id: int
    vice_id: int
    points: float


def _odds(player: SquadOption, weeks: int) -> list[float]:
    if not player.appear:
        return [1.0 if points > 0 else 0.0 for points in _points(player, weeks)]
    return [*player.appear[:weeks], *[0.0] * max(weeks - len(player.appear), 0)]


def _points(player: SquadOption, weeks: int) -> list[float]:
    return [*player.proj[:weeks], *[0.0] * max(weeks - len(player.proj), 0)]


@dataclass(frozen=True)
class Pool:
    """Player rows as arrays, with shape (player, gameweek)."""

    players: tuple[SquadOption, ...]
    points: np.ndarray
    appear: np.ndarray
    cost: np.ndarray
    club: np.ndarray
    position: np.ndarray

    @property
    def weeks(self) -> int:
        return int(self.points.shape[1])


def build_pool(players: Sequence[SquadOption], weeks: int) -> Pool:
    return Pool(
        players=tuple(players),
        points=np.array([_points(player, weeks) for player in players], dtype=float),
        appear=np.array([_odds(player, weeks) for player in players], dtype=float),
        cost=np.array([player.cost for player in players], dtype=int),
        club=np.array([player.team_id for player in players], dtype=int),
        position=np.array([player.position_id for player in players], dtype=int),
    )


def squad_values(pool: Pool, squads: np.ndarray) -> np.ndarray:
    """Expected points for each squad and gameweek, shape (squad, gameweek)."""
    parts = [_chunk_values(pool, squads[at : at + CHUNK]) for at in range(0, len(squads), CHUNK)]
    return np.concatenate(parts) if parts else np.zeros((0, pool.weeks))


def _chunk_values(pool: Pool, squads: np.ndarray) -> np.ndarray:
    points, appear = pool.points[squads], pool.appear[squads]

    def ranked(group: slice) -> tuple[np.ndarray, np.ndarray]:
        order = np.argsort(-points[:, group], axis=1, kind="stable")
        return (
            np.take_along_axis(points[:, group], order, axis=1),
            np.take_along_axis(appear[:, group], order, axis=1),
        )

    keeper, keeper_odds = ranked(GKP)
    sure, sure_odds, flex, flex_odds = [], [], [], []
    for group, count in _SURE:
        value, odds = ranked(group)
        sure.append(value[:, :count])
        sure_odds.append(odds[:, :count])
        flex.append(value[:, count:])
        flex_odds.append(odds[:, count:])
    rest, rest_odds = np.concatenate(flex, axis=1), np.concatenate(flex_odds, axis=1)
    order = np.argsort(-rest, axis=1, kind="stable")
    rest = np.take_along_axis(rest, order, axis=1)
    rest_odds = np.take_along_axis(rest_odds, order, axis=1)

    outfield = np.concatenate([*sure, rest[:, :_FLEX_STARTERS]], axis=1)
    outfield_odds = np.concatenate([*sure_odds, rest_odds[:, :_FLEX_STARTERS]], axis=1)
    bench = rest[:, _FLEX_STARTERS:]

    eleven = np.concatenate([keeper[:, :1], outfield], axis=1)
    eleven_odds = np.concatenate([keeper_odds[:, :1], outfield_odds], axis=1)
    top = np.argsort(-eleven, axis=1, kind="stable")[:, :2]
    armband = np.take_along_axis(eleven, top, axis=1)
    captain_odds = np.take_along_axis(eleven_odds, top[:, :1], axis=1)[:, 0]
    doubled = armband[:, 0] + (1.0 - captain_odds) * armband[:, 1]

    # How many outfield starters miss out is close to Poisson, so the first substitute comes on when
    # at least one does, the second when at least two do.
    absent = (1.0 - outfield_odds).sum(axis=1)
    none = np.exp(-absent)
    first = 1.0 - none
    second = first - none * absent
    third = second - none * absent**2 / 2.0
    used = np.stack([1.0 - keeper_odds[:, 0], first, second, third], axis=1)
    used[:, :, 1:] += DEPTH * (1.0 - used[:, :, 1:])
    subs = (used * np.concatenate([keeper[:, 1:], bench], axis=1)).sum(axis=1)
    return eleven.sum(axis=1) + doubled + subs


def best_lineup(players: Sequence[SquadOption], week: int = 0) -> Lineup:
    """The XI, captain and bench order with the most expected points in one gameweek."""

    def points(player: SquadOption) -> float:
        return float(player.proj[week]) if week < len(player.proj) else 0.0

    def ranked(position_id: int) -> list[SquadOption]:
        group = [player for player in players if player.position_id == position_id]
        return sorted(group, key=lambda player: (-points(player), -player.cost, player.id))

    keepers, defenders, midfielders, forwards = (ranked(position) for position in (1, 2, 3, 4))
    if (len(keepers), len(defenders), len(midfielders), len(forwards)) != (2, 5, 5, 3):
        raise ValueError("a squad is 2 goalkeepers, 5 defenders, 5 midfielders and 3 forwards")
    flex = sorted(
        [*defenders[3:], *midfielders[2:], *forwards[1:]],
        key=lambda player: (-points(player), -player.cost, player.id),
    )
    starters = [keepers[0], *defenders[:3], *midfielders[:2], forwards[0], *flex[:_FLEX_STARTERS]]
    armband = sorted(starters, key=lambda player: (-points(player), -player.cost, player.id))
    starters.sort(key=lambda player: (player.position_id, -points(player), player.id))
    return Lineup(
        starters=tuple(player.id for player in starters),
        bench=(keepers[1].id, *(player.id for player in flex[_FLEX_STARTERS:])),
        captain_id=armband[0].id,
        vice_id=armband[1].id,
        points=sum(points(player) for player in starters) + points(armband[0]),
    )
