"""The numbers FPLBud orders things by, which nobody is shown.

They are not points forecasts, though older versions stored some that were. Everything that sends a saved
plan or a tool result out passes through here.
"""

from __future__ import annotations

from typing import Any

FORECAST_KEYS = frozenset(
    {
        "proj", "projs", "proj_by_gw", "projection", "projections", "projected", "projected_points",
        "projected_points_by_gw", "projected_total", "projection_order", "expected_points", "ep_next", "ep_this",
        "expected_gain", "out_proj", "in_proj", "gain", "gain_vs_roll", "xi_gain", "player_gap", "total_delta",
        "net_after_hits", "captain_margin", "plans", "mark", "threat", "current_score",
    }
)


def strip_forecasts(payload: Any) -> Any:
    """The payload without any forecast or internal rating number."""
    if isinstance(payload, dict):
        return {key: strip_forecasts(value) for key, value in payload.items() if key not in FORECAST_KEYS}
    if isinstance(payload, list):
        return [strip_forecasts(item) for item in payload]
    return payload
