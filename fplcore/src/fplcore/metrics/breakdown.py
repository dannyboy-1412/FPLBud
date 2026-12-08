"""Split one gameweek total into the parts the published formula adds up."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fplcore.constants import (
    ALL_METRICS,
    FIXTURE_FORM_WEIGHT,
    PROJ_A_FALLBACK,
    PROJ_B_FALLBACK,
    TEAM_FORM_MATCHES,
    TEAM_FORM_PRIOR_MATCHES,
)
from fplcore.metrics.combine import (
    poisson_clean_sheet,
    projected_points,
    renormalise_weights,
)

PROJ_MODEL_VERSION = "a1-b6"

_FORM_WINDOW = (
    "FPL form blended with an EWMA of up to 5 appearances in the previous 5 gameweeks"
)
_XGI_WINDOW = (
    "previous 5 gameweeks blended 60/40 with the season rate, shrunk toward the position"
)
_MINUTES_WINDOW = "last 6 matches, EWMA, as a fraction of a match"
_HOME_WINDOW = "share of this gameweek's fixtures that are at home"
_VALUE_WINDOW = "season points per million"
_TREND_WINDOW = "transfers this gameweek and the 7-day price change"
_PRIOR = (
    f"the fixture score also shrinks this with a {TEAM_FORM_PRIOR_MATCHES}-match league prior"
)
_BLEND = f"blended {int(FIXTURE_FORM_WEIGHT * 100)}/{int((1 - FIXTURE_FORM_WEIGHT) * 100)} with FDR"


def minutes_fields(share: float) -> dict[str, float]:
    playing = min(max(float(share), 0.0), 1.0)
    return {
        "minutes_share": round(playing, 3),
        "projected_minutes": round(playing * 90.0, 1),
    }


def opponent_attack_sample(
    matches: Sequence[Mapping[str, Any]],
    *,
    limit: int = TEAM_FORM_MATCHES,
) -> tuple[float | None, int]:
    """Mean attacking xG for one club. Goals stand in when xG is 0."""
    totals: list[float] = []
    for match in list(matches)[:limit]:
        played = _attack(match)
        if played is None:
            continue
        totals.append(played)
    if not totals:
        return None, 0
    return sum(totals) / len(totals), len(totals)


def fixture_window(match_count: int) -> str:
    sample = (
        f"last {match_count} finished matches"
        if match_count > 0
        else f"up to the last {TEAM_FORM_MATCHES} finished matches"
    )
    if 0 < match_count < TEAM_FORM_MATCHES:
        sample += f" (fewer than {TEAM_FORM_MATCHES})"
    return (
        f"{sample} of the opponent (xG, falling back to goals when xG is 0); "
        f"{_PRIOR}. {_BLEND}."
    )


def projection_breakdown(
    *,
    scores: Mapping[str, float],
    weights: Mapping[str, float] | None,
    fixture_count: int,
    availability: float,
    playing_share: float,
    position_id: int,
    opponent_xg: float | None = None,
    opponent_matches: int = 0,
    a: float = PROJ_A_FALLBACK,
    b: float = PROJ_B_FALLBACK,
) -> dict[str, Any]:
    norm = renormalise_weights(dict(weights) if weights is not None else None)
    playing = min(max(float(playing_share), 0.0), 1.0)
    score = sum(norm[key] * float(scores.get(key, 0.0) or 0.0) for key in ALL_METRICS)
    total = projected_points(
        score=score,
        fixture_count=fixture_count,
        avail=availability,
        minutes=playing,
        a=a,
        b=b,
    )
    scale = max(int(fixture_count), 0) * float(availability) * playing
    raw = {"base": scale * a}
    raw.update({key: scale * b * norm[key] * float(scores.get(key, 0.0) or 0.0) for key in ALL_METRICS})
    components = _round_to_total(raw, total)
    displayed = round(total, 2)
    payload: dict[str, Any] = {
        "projected_points": displayed,
        "fixture_count": int(fixture_count),
        "availability": round(float(availability), 3),
        **minutes_fields(playing),
        "model_version": PROJ_MODEL_VERSION,
        "windows": {
            "form": _FORM_WINDOW,
            "fixture": fixture_window(opponent_matches),
            "home": _HOME_WINDOW,
            "xgi": _XGI_WINDOW,
            "value": _VALUE_WINDOW,
            "minutes": _MINUTES_WINDOW,
            "trend": _TREND_WINDOW,
        },
        "components": components,
    }
    if int(position_id) in {1, 2}:
        probability = None if opponent_xg is None else round(poisson_clean_sheet(opponent_xg), 3)
        payload["clean_sheet"] = {
            "probability": probability,
            "match_count": opponent_matches,
            "window": fixture_window(opponent_matches),
            "fixture_points": components["fixture"],
        }
    return payload


def _round_to_total(parts: Mapping[str, float], total: float, *, ndigits: int = 2) -> dict[str, float]:
    rounded = {key: round(value, ndigits) for key, value in parts.items()}
    target = round(total, ndigits)
    delta = round(target - sum(rounded.values()), ndigits)
    if delta != 0 and rounded:
        key = max(rounded, key=lambda name: abs(parts[name]))
        rounded[key] = round(rounded[key] + delta, ndigits)
    return rounded


def _attack(match: Mapping[str, Any]) -> float | None:
    if "xg_for" not in match and "goals" not in match:
        return None
    xg = float(match.get("xg_for") or 0)
    if xg > 0:
        return xg
    return float(match.get("goals") or 0)
