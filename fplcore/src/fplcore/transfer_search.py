"""Find the transfers worth making this gameweek, and say what waiting would be worth instead.

A set of transfers is judged on the whole run of gameweeks: the best XI each week, the captain, and
the bench only as far as it is likely to be used. A free transfer that is kept is not given a made-up
price. The search plays the next gameweek too, so rolling is worth whatever two transfers next week
could do, and a move made now has to beat that.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from fplcore.constants import MAX_FREE_TRANSFERS, SQUAD_SELECT
from fplcore.projections import SquadOption
from fplcore.squad_value import Pool, build_pool, squad_values

HORIZON = 3
TEAM_LIMIT = 3


@dataclass(frozen=True)
class SearchTuning:
    """Chosen by replaying gameweeks 6-16 of 2026/27 from real managers' squads.

    Looking 4 or 5 weeks ahead scored worse than 3. The values below barely change the result.
    """

    # Later weeks count for less: projections age, and the squad can change again.
    decay: float = 0.85
    # What a free transfer still in hand after next week is worth, for news nobody has yet.
    spare_value: float = 0.6
    # The best of many noisy projections flatters itself, so a move must clear this to be made.
    margin: float = 0.5


TUNING = SearchTuning()
# Players this unlikely to play next week are not bought.
MIN_BUY_CHANCE = 75
# A player beaten on price and on every gameweek by this many others cannot be the best buy.
_SKYBAND = 3
_EXACT = 3_000
_BEAM = 250
_KEEP = 5
_OTHER_SALES = 3


@dataclass(frozen=True)
class TransferSet:
    """Transfers to make now, and the squad's expected points by gameweek once they are made."""

    moves: tuple[tuple[int, int], ...]
    squad_ids: tuple[int, ...]
    by_gw: tuple[float, ...]
    # Decayed points over the horizon with these moves and then the squad left alone.
    held: float
    # The same with next week's best transfers added. This is what options are ranked on.
    planned: float
    next_moves: tuple[tuple[int, int], ...]
    bank_after: int


@dataclass(frozen=True)
class SearchResult:
    roll: TransferSet
    # Best first by planned value, without the roll.
    sets: tuple[TransferSet, ...]


def can_buy(player: SquadOption) -> bool:
    if player.in_squad or not player.can_in or sum(player.proj) <= 0:
        return False
    projection = player.projection
    if projection is None:
        return True
    chance = projection.chance_of_playing_next_round
    if chance is None:
        return projection.status == "a"
    return chance >= MIN_BUY_CHANCE


def ordered_squad(players: Sequence[SquadOption]) -> list[SquadOption]:
    squad = [player for player in players if player.in_squad]
    counts = {position: sum(p.position_id == position for p in squad) for position in SQUAD_SELECT}
    if counts != SQUAD_SELECT:
        raise ValueError("a squad is 2 goalkeepers, 5 defenders, 5 midfielders and 3 forwards")
    return sorted(squad, key=lambda player: (player.position_id, player.id))


def _skyband(pool: Pool, rows: np.ndarray) -> np.ndarray:
    """Drop players that several others in the position beat on price and in every gameweek."""
    kept: list[int] = []
    for position in SQUAD_SELECT:
        group = rows[pool.position[rows] == position]
        points, cost = pool.points[group], pool.cost[group]
        better = (cost[:, None] <= cost[None, :]) & (points[:, None] >= points[None, :]).all(axis=2)
        strict = (cost[:, None] < cost[None, :]) | (points[:, None] > points[None, :]).any(axis=2)
        beaten_by = (better & strict).sum(axis=0)
        kept.extend(int(row) for row in group[beaten_by < _SKYBAND])
    return np.array(kept, dtype=int)


@dataclass(frozen=True)
class _State:
    """A squad mid-search: pool rows by slot, with what each slot would sell for."""

    squad: np.ndarray
    sell: np.ndarray
    locked: np.ndarray
    bank: int


@dataclass
class _Found:
    """Transfer sets of one size, as swapped slots and the rows that fill them."""

    slots: np.ndarray
    rows: np.ndarray
    value: np.ndarray
    spend: np.ndarray
    legal: np.ndarray


def _squads(state: _State, slots: np.ndarray, rows: np.ndarray) -> np.ndarray:
    squads = np.repeat(state.squad[None, :], len(slots), axis=0)
    np.put_along_axis(squads, slots, rows, axis=1)
    return squads


def _club_ok(pool: Pool, state: _State, squads: np.ndarray) -> np.ndarray:
    """At most three per club. A club already over the limit may not grow."""
    clubs = np.sort(pool.club[squads], axis=1)
    over = (clubs[:, TEAM_LIMIT:] == clubs[:, :-TEAM_LIMIT]).any(axis=1)
    if not over.any():
        return ~over
    ids, counts = np.unique(pool.club[state.squad], return_counts=True)
    allowed = {int(club): max(int(count), TEAM_LIMIT) for club, count in zip(ids, counts, strict=True)}
    for row in np.flatnonzero(over):
        found, seen = np.unique(pool.club[squads[row]], return_counts=True)
        over[row] = any(
            count > allowed.get(int(club), TEAM_LIMIT) for club, count in zip(found, seen, strict=True)
        )
    return ~over


def _score(pool: Pool, state: _State, slots: np.ndarray, rows: np.ndarray, weights: np.ndarray) -> _Found:
    squads = _squads(state, slots, rows)
    spend = (pool.cost[rows] - state.sell[slots]).sum(axis=1)
    return _Found(
        slots=slots,
        rows=rows,
        value=squad_values(pool, squads) @ weights,
        spend=spend,
        legal=(spend <= state.bank) & _club_ok(pool, state, squads),
    )


def _singles(pool: Pool, state: _State, buys: np.ndarray, weights: np.ndarray) -> _Found:
    slots: list[int] = []
    rows: list[int] = []
    owned = set(state.squad.tolist())
    for slot, row in enumerate(state.squad):
        if state.locked[slot]:
            continue
        for buy in buys[pool.position[buys] == pool.position[row]]:
            if int(buy) not in owned:
                slots.append(slot)
                rows.append(int(buy))
    shape = (len(slots), 1)
    return _score(
        pool, state, np.array(slots, dtype=int).reshape(shape), np.array(rows, dtype=int).reshape(shape), weights
    )


def _extend(
    pool: Pool, state: _State, found: _Found, singles: _Found, base: float, weights: np.ndarray
) -> _Found | None:
    """Add one more transfer to the best sets so far, including sets that are not affordable yet."""
    order = np.argsort(-found.value, kind="stable")
    keep = np.concatenate([order[:_BEAM], order[found.legal[order]][:_BEAM]])
    # Sales that free money look bad on their own, so the cheapest sets stay in as well.
    keep = np.unique(np.concatenate([keep, np.argsort(found.spend, kind="stable")[: _BEAM // 2]]))
    left = np.repeat(keep, len(singles.value))
    right = np.tile(np.arange(len(singles.value)), len(keep))
    slot, row = singles.slots[right, 0], singles.rows[right, 0]
    fresh = (found.slots[left] < slot[:, None]).all(axis=1) & (found.rows[left] != row[:, None]).all(axis=1)
    cheap = found.spend[left] + singles.spend[right] <= state.bank
    left, right = left[fresh], right[fresh]
    cheap = cheap[fresh]
    if not len(left):
        return None
    guess = found.value[left] + singles.value[right] - base
    ranked = np.argsort(-guess, kind="stable")
    affordable = ranked[cheap[ranked]][:_EXACT]
    stretch = ranked[~cheap[ranked]][: _EXACT // 3]
    chosen = np.concatenate([affordable, stretch])
    left, right = left[chosen], right[chosen]
    return _score(
        pool,
        state,
        np.concatenate([found.slots[left], singles.slots[right]], axis=1),
        np.concatenate([found.rows[left], singles.rows[right]], axis=1),
        weights,
    )


def _by_count(pool: Pool, state: _State, buys: np.ndarray, weights: np.ndarray, most: int) -> list[_Found]:
    if most <= 0 or not len(buys):
        return []
    singles = _singles(pool, state, buys, weights)
    if not len(singles.value):
        return []
    base = float((squad_values(pool, state.squad[None, :]) @ weights)[0])
    found = [singles]
    while len(found) < most:
        larger = _extend(pool, state, found[-1], singles, base, weights)
        if larger is None:
            break
        found.append(larger)
    return found


def _top(found: _Found, count: int) -> list[int]:
    order = np.argsort(-found.value, kind="stable")
    return [int(at) for at in order[found.legal[order]][:count]]


def _shortlist(found: _Found) -> list[int]:
    """The best few sets, plus the best sets that sell somebody else, so the options are not all one sale."""
    order = _top(found, len(found.value))
    chosen = order[:_KEEP]
    sales = {tuple(found.slots[at]) for at in chosen}
    for at in order[_KEEP:]:
        if len(chosen) >= _KEEP + _OTHER_SALES:
            break
        if tuple(found.slots[at]) not in sales:
            sales.add(tuple(found.slots[at]))
            chosen.append(at)
    return chosen


def _after(pool: Pool, state: _State, slots: np.ndarray, rows: np.ndarray, spend: int) -> _State:
    squad, sell, locked = state.squad.copy(), state.sell.copy(), state.locked.copy()
    squad[slots], sell[slots], locked[slots] = rows, pool.cost[rows], False
    return _State(squad, sell, locked, state.bank - int(spend))


def _spare(free_transfers: int, tuning: SearchTuning) -> float:
    return tuning.spare_value * min(max(free_transfers, 0), MAX_FREE_TRANSFERS - 1)


def _with_next_week(
    pool: Pool, state: _State, buys: np.ndarray, weights: np.ndarray, free_next: int, tuning: SearchTuning
) -> tuple[float, tuple[tuple[int, int], ...]]:
    """Points this week with this squad, then the best use of next week's free transfers."""
    values = squad_values(pool, state.squad[None, :])[0]
    if pool.weeks < 2:
        return float(values @ weights) + _spare(free_next, tuning), ()
    later = weights.copy()
    later[0] = 0.0
    best, moves = float(values @ later) + _spare(free_next, tuning), ()
    for used, found in enumerate(_by_count(pool, state, buys, later, min(free_next, 2)), start=1):
        for at in _top(found, 1):
            total = float(found.value[at]) + _spare(free_next - used, tuning) - tuning.margin * used
            if total > best:
                best, moves = total, _named(pool, state, found.slots[at], found.rows[at])
    return float(values[0] * weights[0]) + best, moves


def _named(pool: Pool, state: _State, slots: np.ndarray, rows: np.ndarray) -> tuple[tuple[int, int], ...]:
    """Pair each sale with a buy in the same position, dearest with dearest."""
    pairs: list[tuple[int, int]] = []
    positions = pool.position[rows]
    for position in sorted(set(positions.tolist())):
        here = positions == position
        outs = sorted(state.squad[slots[here]].tolist(), key=lambda row: (-pool.cost[row], row))
        ins = sorted(rows[here].tolist(), key=lambda row: (-pool.cost[row], row))
        pairs.extend(
            (pool.players[out].id, pool.players[into].id) for out, into in zip(outs, ins, strict=True)
        )
    return tuple(pairs)


def search_transfers(
    players: Sequence[SquadOption],
    *,
    bank: int,
    free_transfers: int,
    horizon: int = HORIZON,
    tuning: SearchTuning = TUNING,
) -> SearchResult:
    """The roll and the best sets of free transfers. Points hits are never taken."""
    squad = ordered_squad(players)
    pool = build_pool([*squad, *(player for player in players if can_buy(player))], horizon)
    state = _State(
        squad=np.arange(len(squad)),
        sell=np.array([player.sell for player in squad], dtype=int),
        locked=np.array([player.locked for player in squad], dtype=bool),
        bank=int(bank),
    )
    weights = tuning.decay ** np.arange(horizon, dtype=float)
    buys = _skyband(pool, np.arange(len(squad), len(pool.players)))
    free = max(0, min(MAX_FREE_TRANSFERS, int(free_transfers)))

    def finished(slots: np.ndarray, rows: np.ndarray, spend: int) -> TransferSet:
        after = _after(pool, state, slots, rows, spend)
        values = squad_values(pool, after.squad[None, :])[0]
        # The deadline adds one, and only five can be held.
        free_next = min(free - len(slots) + 1, MAX_FREE_TRANSFERS)
        planned, next_moves = _with_next_week(pool, after, buys, weights, free_next, tuning)
        return TransferSet(
            moves=_named(pool, state, slots, rows),
            squad_ids=tuple(pool.players[row].id for row in after.squad),
            by_gw=tuple(float(value) for value in values),
            held=float(values @ weights),
            planned=planned,
            next_moves=next_moves,
            bank_after=after.bank,
        )

    nothing = np.zeros(0, dtype=int)
    sets = [
        finished(found.slots[at], found.rows[at], int(found.spend[at]))
        for found in _by_count(pool, state, buys, weights, free)
        for at in _shortlist(found)
    ]
    sets.sort(key=lambda item: (-_net(item, tuning), len(item.moves), item.moves))
    return SearchResult(roll=finished(nothing, nothing, 0), sets=tuple(sets))


def _net(item: TransferSet, tuning: SearchTuning = TUNING) -> float:
    return item.planned - tuning.margin * len(item.moves)


def recommended(result: SearchResult, tuning: SearchTuning = TUNING) -> TransferSet:
    """The best set of moves when it beats keeping the free transfer, otherwise the roll."""
    best = result.sets[0] if result.sets else None
    return best if best is not None and _net(best, tuning) > result.roll.planned else result.roll
