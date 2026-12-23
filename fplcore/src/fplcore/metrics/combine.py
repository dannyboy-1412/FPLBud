from __future__ import annotations

import math
import re
from datetime import date
from itertools import pairwise

# FPL writes "Thigh injury - Expected back 27 Dec" or "Suspended until 29 Dec".
_RETURN = re.compile(r"(?:expected back|suspended until)\s+(\d{1,2})\s+([a-z]{3})", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# Return dates slip, and a first match back is often a short one. By weeks since the date.
_BACK_FROM_INJURY = (0.7, 0.85, 0.9)
# Ruled out with no date given, from the second gameweek on. Regulars who missed three matches in
# 2026/27 were back at rates of 0.28, 0.40, 0.46, 0.44 and 0.50, and those include players who were
# only benched, so these sit lower.
_NO_DATE = (0.15, 0.25, 0.35, 0.4, 0.45)
# How often players came on, by expected share of the match, over gameweeks 6-16 of 2026/27.
_APPEARED = (
    (0.0, 0.0), (0.06, 0.29), (0.15, 0.56), (0.27, 0.61), (0.42, 0.69),
    (0.58, 0.8), (0.7, 0.85), (0.8, 0.91), (0.89, 0.925), (0.96, 0.97), (1.0, 0.98),
)


def return_date(news: str, near: date) -> date | None:
    """The date FPL expects a player back. It has no year, so take the one closest to ``near``."""
    match = _RETURN.search(news or "")
    if match is None or match.group(2).lower() not in _MONTHS:
        return None
    day, month = int(match.group(1)), _MONTHS.index(match.group(2).lower()) + 1
    found: list[date] = []
    for year in (near.year - 1, near.year, near.year + 1):
        try:
            found.append(date(year, month, day))
        except ValueError:
            continue
    return min(found, key=lambda item: abs((item - near).days), default=None)


def availability(
    *,
    chance_of_playing_next_round: int | None,
    status: str,
    k: int,
    news: str = "",
    kickoff: date | None = None,
) -> float:
    """Chance of being fit. k is the 1-based gameweek in the horizon, kickoff the club's match in it."""
    if status == "u":
        return 0.0
    if chance_of_playing_next_round is None:
        cop = 1.0 if status == "a" else 0.0
    else:
        cop = chance_of_playing_next_round / 100.0
    if cop > 0 or k == 1 or status not in {"i", "s"}:
        return 1.0 - (1.0 - cop) * (0.5 ** (k - 1))
    back = return_date(news, kickoff) if kickoff is not None else None
    if back is None or kickoff is None:
        return _NO_DATE[min(k - 2, len(_NO_DATE) - 1)]
    if kickoff < back:
        return 0.0
    if status == "s":
        return 1.0
    return _BACK_FROM_INJURY[min((kickoff - back).days // 7, len(_BACK_FROM_INJURY) - 1)]


def playing_share(expected_minutes: float, fixture_count: int) -> float:
    """Expected share of the pitch time on offer, before injury status."""
    if fixture_count <= 0:
        return 0.0
    return min(max(expected_minutes / (90.0 * fixture_count), 0.0), 1.0)


def appear_odds(share: float, avail: float) -> float:
    """Chance of getting on the pitch, from the share of the match a player is expected to play."""
    playing = min(max(share, 0.0), 1.0)
    for (low, odds_low), (high, odds_high) in pairwise(_APPEARED):
        if playing <= high:
            return (odds_low + (odds_high - odds_low) * (playing - low) / (high - low)) * avail
    return _APPEARED[-1][1] * avail


def projected_points(*, expected_points: float, avail: float) -> float:
    """Expected points once the chance of being available is applied."""
    return expected_points * avail


def poisson_clean_sheet(xgc90: float) -> float:
    return math.exp(-max(xgc90, 0.0))
