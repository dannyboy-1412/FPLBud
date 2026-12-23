"""The search has to find what trying everything would find, and stay inside the rules."""

from __future__ import annotations

import random
from itertools import combinations

import numpy as np
import pytest

from fplcore.constants import SQUAD_MAX_PLAY, SQUAD_MIN_PLAY, SQUAD_SELECT
from fplcore.projections import SquadOption
from fplcore.squad_value import best_lineup, build_pool, squad_values
from fplcore.transfer_search import TUNING, recommended, search_transfers


def option(player_id: int, position: int, points: list[float], **changes: object) -> SquadOption:
    values: dict[str, object] = {
        "id": player_id, "web_name": f"P{player_id}", "team_id": player_id, "position_id": position,
        "cost": 50, "sell": 50, "in_squad": True, "can_in": True, "locked": False,
        "proj": points, "scores_gw1": {}, "appear": [0.9] * len(points),
    }
    return SquadOption(**{**values, **changes})  # type: ignore[arg-type]


def world(seed: int, buys: int = 12) -> list[SquadOption]:
    rng = random.Random(seed)

    def points() -> list[float]:
        return [round(rng.uniform(1, 7), 2) for _ in range(3)]

    squad = [position for position, count in SQUAD_SELECT.items() for _ in range(count)]
    owned = [
        option(at + 1, position, points(), sell=rng.randint(40, 90), team_id=at % 8)
        for at, position in enumerate(squad)
    ]
    field = [
        option(100 + at, 1 + at % 4, points(), cost=rng.randint(40, 90), in_squad=False, team_id=rng.randint(0, 9))
        for at in range(buys)
    ]
    return owned + field


def test_best_lineup_matches_trying_every_formation() -> None:
    for seed in range(20):
        squad = [player for player in world(seed) if player.in_squad]
        lineup = best_lineup(squad)
        best = 0.0
        for eleven in combinations(squad, 11):
            counts = {position: sum(p.position_id == position for p in eleven) for position in SQUAD_MIN_PLAY}
            if all(SQUAD_MIN_PLAY[p] <= counts[p] <= SQUAD_MAX_PLAY[p] for p in counts):
                scores = [player.proj[0] for player in eleven]
                best = max(best, sum(scores) + max(scores))
        assert lineup.points == pytest.approx(best)
        assert next(p for p in squad if p.id == lineup.bench[0]).position_id == 1
        assert lineup.captain_id != lineup.vice_id


@pytest.mark.parametrize("seed", range(6))
def test_one_transfer_is_the_best_legal_one(seed: int) -> None:
    players = world(seed)
    bank = 5
    result = search_transfers(players, bank=bank, free_transfers=1)
    squad = sorted((p for p in players if p.in_squad), key=lambda p: (p.position_id, p.id))
    weights = TUNING.decay ** np.arange(3.0)
    best = -1.0
    for slot, out in enumerate(squad):
        for into in players:
            if into.in_squad or into.position_id != out.position_id or into.cost > out.sell + bank:
                continue
            after = [*squad[:slot], into, *squad[slot + 1 :]]
            clubs = [player.team_id for player in after]
            if max(clubs.count(club) for club in clubs) > 3:
                continue
            value = squad_values(build_pool(after, 3), np.arange(15)[None, :])[0] @ weights
            best = max(best, float(value))
    assert max(item.held for item in result.sets) == pytest.approx(best)


@pytest.mark.parametrize("seed", range(6))
def test_every_set_can_really_be_made(seed: int) -> None:
    players = world(seed, buys=30)
    by_id = {player.id: player for player in players}
    result = search_transfers(players, bank=12, free_transfers=3)
    assert result.sets
    for item in result.sets:
        outs, ins = [out for out, _ in item.moves], [into for _, into in item.moves]
        assert len(set(outs)) == len(outs) == len(set(ins)) <= 3
        assert all(by_id[i].in_squad for i in outs) and not any(by_id[i].in_squad for i in ins)
        assert all(by_id[out].position_id == by_id[into].position_id for out, into in item.moves)
        left = 12 + sum(by_id[i].sell for i in outs) - sum(by_id[i].cost for i in ins)
        assert left == item.bank_after >= 0
        clubs = [by_id[i].team_id for i in item.squad_ids]
        assert max(clubs.count(club) for club in clubs) <= 3


def test_players_unlikely_to_play_or_locked_are_left_alone() -> None:
    players = [
        *(player for player in world(1) if player.in_squad),
        option(200, 4, [20.0] * 3, in_squad=False, can_in=False),
    ]
    assert not search_transfers(players, bank=100, free_transfers=1).sets
    held = [option(p.id, p.position_id, list(p.proj), locked=True) for p in players if p.in_squad]
    star = option(201, 4, [20.0] * 3, in_squad=False)
    assert not search_transfers([*held, star], bank=100, free_transfers=1).sets


def test_a_small_gain_is_not_worth_a_transfer_and_a_big_one_is() -> None:
    squad = [
        option(at + 1, position, [4.0] * 3)
        for at, position in enumerate(p for p, count in SQUAD_SELECT.items() for _ in range(count))
    ]
    small = search_transfers([*squad, option(300, 3, [4.1] * 3, in_squad=False)], bank=0, free_transfers=1)
    assert recommended(small) is small.roll
    big = search_transfers([*squad, option(300, 3, [8.0] * 3, in_squad=False)], bank=0, free_transfers=1)
    assert [into for _, into in recommended(big).moves] == [300]


def test_no_free_transfer_means_no_sets() -> None:
    result = search_transfers(world(2), bank=50, free_transfers=0)
    assert result.sets == ()
    assert recommended(result) is result.roll
