"""What a 15-man squad is worth: the best XI each gameweek, the armband and the bench.

Many squads are scored at once, so a search can compare thousands of transfer sets. Every squad is
15 player rows in position order: two goalkeepers, five defenders, five midfielders, three forwards.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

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
    rating: float


def _odds(player: SquadOption, weeks: int) -> list[float]:
    if not player.appear:
        return [1.0 if points > 0 else 0.0 for points in _points(player, weeks)]
    return [*player.appear[:weeks], *[0.0] * max(weeks - len(player.appear), 0)]


def _points(player: SquadOption, weeks: int) -> list[float]:
    return [*player.proj[:weeks], *[0.0] * max(weeks - len(player.proj), 0)]


def _armband(player: SquadOption, weeks: int) -> list[float]:
    return _points(replace(player, proj=player.armband or player.proj), weeks)


@dataclass(frozen=True)
class Pool:
    """Player rows as arrays, with shape (player, gameweek)."""

    players: tuple[SquadOption, ...]
    points: np.ndarray
    appear: np.ndarray
    # Who gets the captaincy. The rating is what gets doubled.
    armband: np.ndarray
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
        armband=np.array([_armband(player, weeks) for player in players], dtype=float),
        cost=np.array([player.cost for player in players], dtype=int),
        club=np.array([player.team_id for player in players], dtype=int),
        position=np.array([player.position_id for player in players], dtype=int),
    )


def squad_values(pool: Pool, squads: np.ndarray) -> np.ndarray:
    """What each squad is worth in each gameweek, shape (squad, gameweek)."""
    parts = [_chunk_values(pool, squads[at : at + CHUNK]) for at in range(0, len(squads), CHUNK)]
    return np.concatenate(parts) if parts else np.zeros((0, pool.weeks))


def _chunk_values(pool: Pool, squads: np.ndarray) -> np.ndarray:
    # Rating, odds of playing and captain score, stacked so that one sort moves all three.
    table = np.stack([pool.points[squads], pool.appear[squads], pool.armband[squads]], axis=-1)

    def ranked(rows: np.ndarray) -> np.ndarray:
        order = np.argsort(-rows[..., 0], axis=1, kind="stable")
        return np.take_along_axis(rows, order[..., None], axis=1)

    keeper = ranked(table[:, GKP])
    groups = [(ranked(table[:, group]), count) for group, count in _SURE]
    rest = ranked(np.concatenate([rows[:, count:] for rows, count in groups], axis=1))
    outfield = np.concatenate([*(rows[:, :count] for rows, count in groups), rest[:, :_FLEX_STARTERS]], axis=1)
    bench = rest[:, _FLEX_STARTERS:]

    eleven = np.concatenate([keeper[:, :1], outfield], axis=1)
    top = np.argsort(-eleven[..., 2], axis=1, kind="stable")[:, :2]
    armband = np.take_along_axis(eleven, top[..., None], axis=1)
    doubled = armband[:, 0, :, 0] + (1.0 - armband[:, 0, :, 1]) * armband[:, 1, :, 0]

    # How many outfield starters miss out is close to Poisson, so the first substitute comes on when
    # at least one does, the second when at least two do.
    absent = (1.0 - outfield[..., 1]).sum(axis=1)
    none = np.exp(-absent)
    first = 1.0 - none
    second = first - none * absent
    third = second - none * absent**2 / 2.0
    used = np.stack([1.0 - keeper[:, 0, :, 1], first, second, third], axis=1)
    used[:, :, 1:] += DEPTH * (1.0 - used[:, :, 1:])
    subs = (used * np.concatenate([keeper[:, 1:], bench], axis=1)[..., 0]).sum(axis=1)
    value: np.ndarray = eleven[..., 0].sum(axis=1) + doubled + subs
    return value


def best_lineup(players: Sequence[SquadOption], week: int = 0) -> Lineup:
    """The XI, captain and bench order that rate best in one gameweek."""

    def points(player: SquadOption) -> float:
        return float(player.proj[week]) if week < len(player.proj) else 0.0

    def captaincy(player: SquadOption) -> float:
        return float(player.armband[week]) if week < len(player.armband) else points(player)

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
    armband = sorted(starters, key=lambda player: (-captaincy(player), -points(player), -player.cost, player.id))
    starters.sort(key=lambda player: (player.position_id, -points(player), player.id))
    return Lineup(
        starters=tuple(player.id for player in starters),
        bench=(keepers[1].id, *(player.id for player in flex[_FLEX_STARTERS:])),
        captain_id=armband[0].id,
        vice_id=armband[1].id,
        rating=sum(points(player) for player in starters) + points(armband[0]),
    )
