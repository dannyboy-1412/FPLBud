from __future__ import annotations

import math


def availability(
    *,
    chance_of_playing_next_round: int | None,
    status: str,
    k: int,
) -> float:
    """k is 1-based index of the upcoming gameweek in the horizon."""
    if status == "u":
        return 0.0
    if chance_of_playing_next_round is None:
        cop = 1.0 if status == "a" else 0.0
    else:
        cop = chance_of_playing_next_round / 100.0
    return 1.0 - (1.0 - cop) * (0.5 ** (k - 1))


def playing_share(expected_minutes: float, fixture_count: int) -> float:
    """Expected share of the pitch time on offer, before injury status."""
    if fixture_count <= 0:
        return 0.0
    return min(max(expected_minutes / (90.0 * fixture_count), 0.0), 1.0)


def projected_points(*, expected_points: float, avail: float) -> float:
    """Expected points once the chance of being available is applied."""
    return expected_points * avail


def poisson_clean_sheet(xgc90: float) -> float:
    return math.exp(-max(xgc90, 0.0))
