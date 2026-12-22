from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

# Longer than any pre-season planning, shorter than the gap back to last season's final gameweek.
PRE_SEASON = timedelta(days=60)


def pick_upcoming_gameweek(
    gameweeks: Sequence[Mapping[str, Any]],
    now: datetime,
) -> Mapping[str, Any] | None:
    """Gameweek still open for planning.

    ``is_next`` is correct after a fresh ingest. A stale copy keeps the previous
    gameweek flagged once its deadline has passed, so roll forward to the next
    deadline that is still ahead.
    """
    if not gameweeks:
        return None
    moment = _as_utc(now)
    flagged = next((gameweek for gameweek in gameweeks if gameweek.get("is_next")), None)
    flagged_deadline = _deadline(flagged) if flagged is not None else None
    if flagged is not None and flagged_deadline is not None and flagged_deadline > moment:
        return flagged
    upcoming = [gameweek for gameweek in gameweeks if _is_after(gameweek, moment)]
    if upcoming:
        return min(upcoming, key=lambda gameweek: (_deadline(gameweek), int(gameweek["id"])))
    return max(gameweeks, key=lambda gameweek: int(gameweek["id"]))


def pick_started_gameweek(
    gameweeks: Sequence[Mapping[str, Any]],
    now: datetime,
) -> Mapping[str, Any] | None:
    """Latest gameweek whose deadline has passed."""
    moment = _as_utc(now)
    started = [gameweek for gameweek in gameweeks if _is_due(gameweek, moment)]
    if started:
        return max(started, key=lambda gameweek: (_deadline(gameweek), int(gameweek["id"])))
    return next((gameweek for gameweek in gameweeks if gameweek.get("is_current")), None)


def gameweek_id_at(gameweeks: Sequence[Mapping[str, Any]], moment: datetime) -> int | None:
    """Gameweek a manager was planning for at ``moment``.

    That is the first one whose deadline was still ahead, or the last one once
    the season is over. ``None`` when ``moment`` belongs to an earlier season.
    """
    dated = sorted(
        (deadline, int(gameweek["id"]))
        for gameweek in gameweeks
        if (deadline := _deadline(gameweek)) is not None
    )
    if not dated:
        return None
    at = _as_utc(moment)
    if at < dated[0][0] - PRE_SEASON:
        return None
    return next((gw_id for deadline, gw_id in dated if deadline > at), dated[-1][1])


def _is_after(gameweek: Mapping[str, Any], moment: datetime) -> bool:
    deadline = _deadline(gameweek)
    return deadline is not None and deadline > moment


def _is_due(gameweek: Mapping[str, Any], moment: datetime) -> bool:
    deadline = _deadline(gameweek)
    return deadline is not None and deadline <= moment


def _deadline(gameweek: Mapping[str, Any] | None) -> datetime | None:
    if gameweek is None:
        return None
    value = gameweek.get("deadline_time")
    if not isinstance(value, datetime):
        return None
    return _as_utc(value)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
