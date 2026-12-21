"""Player-level figures for chat analysis. Every number a reply quotes is computed here."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

HAUL_POINTS = 10
BLANK_POINTS = 2
EARLY_SUB_MINUTES = 60


def per90(total: float | int | None, minutes: int) -> float | None:
    if total is None or minutes < 90:
        return None
    return round(float(total) * 90 / minutes, 2)


def rate(part: int, whole: int) -> int | None:
    """Whole-number percentage, or None when there is nothing to divide by."""
    if whole <= 0:
        return None
    return round(100 * part / whole)


def _num(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value))
    except ValueError:
        return None


def appearance_summary(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Totals over match rows. Rows with 0 minutes count as matches, not appearances."""
    apps = starts = minutes = points = goals = assists = clean_sheets = bonus = 0
    returns = hauls = blanks = early_subs = 0
    xg = xa = 0.0
    has_xg = False
    for row in rows:
        mins = int(row.get("minutes") or 0)
        if mins <= 0:
            continue
        pts = int(row.get("total_points") or 0)
        scored = int(row.get("goals_scored") or 0)
        assisted = int(row.get("assists") or 0)
        started = int(row.get("starts") or 0) > 0
        apps += 1
        starts += 1 if started else 0
        minutes += mins
        points += pts
        goals += scored
        assists += assisted
        clean_sheets += int(row.get("clean_sheets") or 0)
        bonus += int(row.get("bonus") or 0)
        returns += 1 if scored or assisted else 0
        hauls += 1 if pts >= HAUL_POINTS else 0
        blanks += 1 if pts <= BLANK_POINTS else 0
        early_subs += 1 if started and mins < EARLY_SUB_MINUTES else 0
        match_xg = _num(row.get("expected_goals"))
        match_xa = _num(row.get("expected_assists"))
        if match_xg is not None or match_xa is not None:
            has_xg = True
            xg += match_xg or 0.0
            xa += match_xa or 0.0
    summary: dict[str, Any] = {
        "apps": apps,
        "starts": starts,
        "minutes": minutes,
        "points": points,
        "points_per_app": round(points / apps, 1) if apps else None,
        "goals": goals,
        "assists": assists,
        "clean_sheets": clean_sheets,
        "bonus": bonus,
        "goal_or_assist_apps": returns,
        "return_rate_pct": rate(returns, apps),
        "hauls_10_plus": hauls,
        "blanks_2_or_less": blanks,
        "early_subs": early_subs,
    }
    if has_xg:
        summary["xg"] = round(xg, 2)
        summary["xa"] = round(xa, 2)
        summary["xgi_per90"] = per90(xg + xa, minutes)
    return summary


def season_profile(player: dict[str, Any]) -> dict[str, Any]:
    """Season totals from the players row, with per-90 and finishing figures."""
    minutes = int(player.get("minutes") or 0)
    points = int(player.get("total_points") or 0)
    goals = int(player.get("goals_scored") or 0)
    assists = int(player.get("assists") or 0)
    xg = _num(player.get("expected_goals")) or 0.0
    xa = _num(player.get("expected_assists")) or 0.0
    price = _num(player.get("now_cost")) or 0.0
    return {
        "points": points,
        "points_per_game": _num(player.get("points_per_game")),
        "form": _num(player.get("form")),
        "minutes": minutes,
        "starts": int(player.get("starts") or 0),
        "goals": goals,
        "assists": assists,
        "clean_sheets": int(player.get("clean_sheets") or 0),
        "bonus": int(player.get("bonus") or 0),
        "bps": int(player.get("bps") or 0),
        "defensive_contribution": int(player.get("defensive_contribution") or 0),
        "xg": round(xg, 2),
        "xa": round(xa, 2),
        "xgi": round(xg + xa, 2),
        "xg_per90": per90(xg, minutes),
        "xa_per90": per90(xa, minutes),
        "xgi_per90": per90(xg + xa, minutes),
        "points_per90": per90(points, minutes),
        "goals_minus_xg": round(goals - xg, 2),
        "assists_minus_xa": round(assists - xa, 2),
        "points_per_m": round(points / (price / 10), 1) if price else None,
    }


def finishing_read(goals_minus_xg: float, xg: float) -> str:
    """Plain label for goals against expected goals. Thresholds are deliberate, not tuned."""
    if xg < 1.0:
        return "too_few_chances_to_judge"
    if goals_minus_xg >= 2.0:
        return "scoring_above_xg"
    if goals_minus_xg <= -2.0:
        return "scoring_below_xg"
    return "in_line_with_xg"


def trend(recent_per90: float | None, season_per90: float | None) -> str | None:
    if recent_per90 is None or season_per90 is None:
        return None
    if season_per90 <= 0:
        return "rising" if recent_per90 > 0 else "flat"
    ratio = recent_per90 / season_per90
    if ratio >= 1.2:
        return "rising"
    if ratio <= 0.8:
        return "falling"
    return "flat"


def position_ranks(
    player_id: int,
    peers: list[dict[str, Any]],
    *,
    min_minutes: int,
) -> dict[str, Any]:
    """Rank one player among same-position peers with enough minutes. 1 is best."""
    pool = [row for row in peers if int(row.get("minutes") or 0) >= min_minutes]
    if not any(int(row["id"]) == player_id for row in pool):
        return {"pool": len(pool), "note": "too few minutes to rank"}
    keys: dict[str, Callable[[dict[str, Any]], float]] = {
        "points": lambda row: float(row.get("total_points") or 0),
        "xgi_per90": _xgi_per90,
        "form": lambda row: _num(row.get("form")) or 0.0,
        "points_per_m": lambda row: float(row.get("total_points") or 0)
        / max((_num(row.get("now_cost")) or 1.0) / 10, 0.1),
        "defensive_contribution": lambda row: float(row.get("defensive_contribution") or 0),
    }
    ranks: dict[str, Any] = {"pool": len(pool)}
    for name, key in keys.items():
        mine = next(key(row) for row in pool if int(row["id"]) == player_id)
        ranks[name] = 1 + sum(1 for row in pool if key(row) > mine)
    return ranks


def _xgi_per90(row: dict[str, Any]) -> float:
    xgi = (_num(row.get("expected_goals")) or 0) + (_num(row.get("expected_assists")) or 0)
    return per90(xgi, int(row.get("minutes") or 0)) or 0.0


def season_lines(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One line per earlier season from archive match rows (appearances only)."""
    by_season: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_season.setdefault(str(row["season_id"]), []).append(row)
    lines = []
    for season in sorted(by_season, reverse=True):
        summary = appearance_summary(by_season[season])
        line = {
            "season": season,
            "apps": summary["apps"],
            "starts": summary["starts"],
            "minutes": summary["minutes"],
            "points": summary["points"],
            "points_per_app": summary["points_per_app"],
            "goals": summary["goals"],
            "assists": summary["assists"],
            "clean_sheets": summary["clean_sheets"],
        }
        if "xg" in summary:
            line["xg"] = summary["xg"]
            line["xa"] = summary["xa"]
        lines.append(line)
    return lines


def score_text(goals_for: object, goals_against: object) -> str | None:
    """Scoreline from the subject's side, such as '2-1'."""
    if goals_for is None or goals_against is None:
        return None
    return f"{int(str(goals_for))}-{int(str(goals_against))}"


def result_letter(goals_for: object, goals_against: object) -> str | None:
    if goals_for is None or goals_against is None:
        return None
    gf, ga = int(str(goals_for)), int(str(goals_against))
    return "W" if gf > ga else "L" if gf < ga else "D"
