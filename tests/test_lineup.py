from dataclasses import replace

import pytest

from fplcore.constants import SQUAD_MAX_PLAY, SQUAD_MIN_PLAY
from fplcore.lineup import (
    LineupRejected,
    lineup_cache_hash,
    lineup_from_ratings,
    validate_lineup,
)
from fplcore.optimise import PlayerOpt


def _positions() -> dict[int, int]:
    positions: dict[int, int] = {}
    player_id = 1
    for position, count in [(1, 2), (2, 5), (3, 5), (4, 3)]:
        for _ in range(count):
            positions[player_id] = position
            player_id += 1
    return positions


def _legal() -> dict:
    return {
        "starters": [1, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14],
        "bench": [2, 7, 12, 15],
        "captain_id": 13,
        "vice_id": 8,
        "summary": "Keep the penalty taker on the pitch.",
    }


def test_legal_lineup_passes() -> None:
    lineup = validate_lineup(_legal(), _positions())
    assert lineup.source == "rating"
    assert len(lineup.starters) == 11
    assert lineup.captain_id == 13
    assert lineup.vice_id == 8
    assert lineup.bench[0] == 2
    assert lineup.summary.startswith("Keep")


def test_two_defenders_rejected() -> None:
    payload = _legal()
    payload["starters"] = [1, 3, 4, 8, 9, 10, 11, 12, 13, 14, 15]
    payload["bench"] = [2, 5, 6, 7]
    with pytest.raises(LineupRejected, match="DEF"):
        validate_lineup(payload, _positions())


def test_player_outside_squad_rejected() -> None:
    payload = _legal()
    payload["starters"] = [99, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14]
    with pytest.raises(LineupRejected, match="outside"):
        validate_lineup(payload, _positions())


def test_benched_captain_rejected() -> None:
    payload = _legal()
    payload["captain_id"] = 2
    with pytest.raises(LineupRejected, match="captain must start"):
        validate_lineup(payload, _positions())


def test_duplicated_vice_rejected() -> None:
    payload = _legal()
    payload["vice_id"] = payload["captain_id"]
    with pytest.raises(LineupRejected, match="different"):
        validate_lineup(payload, _positions())


def _fifteen() -> list[PlayerOpt]:
    players: list[PlayerOpt] = []
    player_id = 1
    for position, count in [(1, 2), (2, 5), (3, 5), (4, 3)]:
        for slot in range(count):
            players.append(
                PlayerOpt(
                    id=player_id,
                    web_name=f"P{player_id}",
                    team_id=(player_id % 5) + 1,
                    position_id=position,
                    cost=50,
                    sell=50,
                    in_squad=True,
                    can_in=False,
                    locked=True,
                    proj=[float(slot + 1), 1.0],
                    scores_gw1={"form": 0.5},
                )
            )
            player_id += 1
    return players


def test_the_best_xi_is_legal() -> None:
    players = _fifteen()
    lineup = lineup_from_ratings(players)
    positions = {player.id: player.position_id for player in players}
    assert lineup.source == "rating"
    assert len(lineup.starters) == 11
    assert lineup.captain_id in lineup.starters
    assert lineup.vice_id in lineup.starters
    assert lineup.captain_id != lineup.vice_id
    assert positions[lineup.bench[0]] == 1
    counts: dict[int, int] = {}
    for player_id in lineup.starters:
        counts[positions[player_id]] = counts.get(positions[player_id], 0) + 1
    for position, minimum in SQUAD_MIN_PLAY.items():
        assert counts[position] >= minimum
    for position, maximum in SQUAD_MAX_PLAY.items():
        assert counts[position] <= maximum
    assert set(lineup.starters) | set(lineup.bench) == set(positions)


def test_lineup_cache_hash_tracks_squad_and_weights_only() -> None:
    weights = {"fixture": 0.25, "form": 0.3}
    reordered = {"form": 0.3, "fixture": 0.25}
    assert lineup_cache_hash([3, 1, 2], weights) == lineup_cache_hash([1, 2, 3], reordered)
    assert lineup_cache_hash([1, 2, 3], weights) != lineup_cache_hash([1, 2, 4], weights)
    assert lineup_cache_hash([1, 2, 3], weights) != lineup_cache_hash([1, 2, 3], {**weights, "form": 0.4})


def test_the_armband_follows_the_captain_score_and_not_the_rating() -> None:
    players = [replace(player, armband=[player.proj[0] - 15 * (player.position_id < 3)]) for player in _fifteen()]
    defender = next(player for player in players if player.position_id == 2)
    players[players.index(defender)] = replace(defender, proj=[9.0, 1.0], armband=[-6.0])
    lineup = lineup_from_ratings(players)
    positions = {player.id: player.position_id for player in players}
    assert defender.id in lineup.starters
    assert positions[lineup.captain_id] > 2 and positions[lineup.vice_id] > 2
