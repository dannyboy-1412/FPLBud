"""Evidence cards: what an experienced manager looks at before moving a player.

A card holds real quantities (minutes, xGI, clean sheets, opponents), never the FPLBud projection.
The projection is one average number, so it hides why a player is good and how high they can score.
Signals are plain labels worked out here, so the model reads a finding instead of deriving one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fplcore.constants import DC_THRESHOLD, POSITION_SHORT
from fplcore.stats.analysis import (
    appearance_summary,
    finishing_read,
    per90,
    rate,
    season_profile,
    trend,
)

RECENT_ROUNDS = 6
LEAGUE_SIZE = 20
# The six strongest and six weakest clubs. Everyone between them is average.
STRONG_RANK = 6
WEAK_RANK = 15
NAILED_MINUTES = 80
MIN_POOL_MINUTES = 450
# An hour earns the full appearance points and the clean sheet.
FULL_APPEARANCE = 60
# A match with this many points or fewer counts as a blank.
BLANK_POINTS = 3


@dataclass(frozen=True)
class ClubStrength:
    """Ranks run from 1 to 20. attack_rank 1 is the best attack, defence_rank 1 the best defence."""

    xg_pg: float | None
    xga_pg: float | None
    clean_sheet_pct: int | None
    attack_rank: int
    defence_rank: int
    # Goals let in per match over the whole season. The xG figures cover recent matches only.
    conceded_pg: float | None = None


def club_strengths(
    xg: dict[int, dict[str, Any]],
    clean_sheets: dict[int, int | None],
    conceded: dict[int, float] | None = None,
) -> dict[int, ClubStrength]:
    """Rank clubs on xG created and xG allowed over the recent matches kept in detail."""
    attack = sorted(xg, key=lambda team: -float(xg[team]["xg_pg"]))
    defence = sorted(xg, key=lambda team: float(xg[team]["xga_pg"]))
    return {
        team: ClubStrength(
            xg_pg=float(line["xg_pg"]),
            xga_pg=float(line["xga_pg"]),
            clean_sheet_pct=clean_sheets.get(team),
            attack_rank=attack.index(team) + 1,
            defence_rank=defence.index(team) + 1,
            conceded_pg=(conceded or {}).get(team),
        )
        for team, line in xg.items()
    }


def is_defensive(position_id: int) -> bool:
    return position_id in {1, 2}


def fixture_read(position_id: int, opponent: ClubStrength | None) -> str:
    """How kind an opponent is to this position, from its recent xG and not from the FDR."""
    if opponent is None:
        return "unknown"
    # Defenders want a poor attack. Attackers want a poor defence. A high rank number is poor.
    rank = opponent.attack_rank if is_defensive(position_id) else opponent.defence_rank
    if rank >= WEAK_RANK:
        return "good"
    if rank <= STRONG_RANK:
        return "hard"
    return "average"


def fixture_lines(
    position_id: int,
    team_id: int,
    fixtures: list[dict[str, Any]],
    gws: list[int],
    clubs: dict[int, ClubStrength],
) -> list[dict[str, Any]]:
    """One line per gameweek in the window. A blank has no matches; a double has two."""
    lines = []
    for gw in gws:
        matches = []
        for row in fixtures:
            if row.get("event") != gw or team_id not in (row["team_h"], row["team_a"]):
                continue
            home = int(row["team_h"]) == team_id
            opponent = clubs.get(int(row["team_a"] if home else row["team_h"]))
            match: dict[str, Any] = {
                "opp": row["away_short"] if home else row["home_short"],
                "home": home,
                "read": fixture_read(position_id, opponent),
            }
            if opponent is not None:
                if is_defensive(position_id):
                    match["opp_xg_pg"] = opponent.xg_pg
                else:
                    match["opp_xga_pg"] = opponent.xga_pg
            matches.append(match)
        lines.append({"gw": gw, "matches": matches})
    return lines


def minutes_line(
    rows: list[dict[str, Any]],
    rounds: list[int],
    club_rounds: set[int],
) -> list[int]:
    """Minutes in each recent round, newest first. A match missed counts as 0; a club blank is skipped."""
    played: dict[int, int] = {}
    for row in rows:
        played[int(row["round"])] = played.get(int(row["round"]), 0) + int(row.get("minutes") or 0)
    return [played.get(gw, 0) for gw in rounds if gw in played or gw in club_rounds]


def plays_regularly(minutes: list[int]) -> bool:
    """Whether he lasted an hour in at least two of every three recent gameweeks.

    An average would let two full matches hide four short ones.
    """
    full = sum(value >= FULL_APPEARANCE for value in minutes)
    return bool(minutes) and full * 3 >= len(minutes) * 2


def blanks_running(rows: list[dict[str, Any]]) -> int:
    """How many matches in a row, up to the latest, he has played in without a return."""
    count = 0
    for row in rows:
        if int(row.get("minutes") or 0) == 0:
            continue
        if int(row.get("total_points") or 0) > BLANK_POINTS:
            break
        count += 1
    return count


def price_standing(player: dict[str, Any], players: list[dict[str, Any]]) -> dict[str, Any]:
    """Where his price sits in his position, and the gap to the next one down when he is the dearest."""
    others = [
        int(row["now_cost"])
        for row in players
        if row["position_id"] == player["position_id"] and row["id"] != player["id"]
    ]
    cost = int(player["now_cost"])
    standing: dict[str, Any] = {"price_rank_in_position": 1 + sum(other > cost for other in others)}
    if others and cost > max(others):
        standing["dearer_than_next_by_m"] = round((cost - max(others)) / 10, 1)
    return standing


def evidence_card(
    player: dict[str, Any],
    recent_rows: list[dict[str, Any]],
    *,
    minutes: list[int],
    fixtures: list[dict[str, Any]],
    club: ClubStrength | None,
    season_hauls: int = 0,
) -> dict[str, Any]:
    position = int(player["position_id"])
    season = season_profile(player)
    recent = appearance_summary(recent_rows)
    recent_xgi = recent.get("xgi_per90")
    card: dict[str, Any] = {
        "id": int(player["id"]),
        "name": player["web_name"],
        "team": player["team_short"],
        "pos": POSITION_SHORT.get(position, "?"),
        "price_m": round(int(player["now_cost"]) / 10, 1),
        "own": float(player.get("selected_by_percent") or 0),
        "points": season["points"],
        "ppg": season["points_per_game"],
        "starts": season["starts"],
        "last_mins": minutes,
        "last_pts": [int(row.get("total_points") or 0) for row in recent_rows],
        "hauls_season": season_hauls,
    }
    if player.get("status") not in {"a", None, ""} or _flagged(player):
        card["status"] = player.get("status")
        card["chance"] = player.get("chance_of_playing_next_round")
        card["news"] = player.get("news") or ""
    if position != 1:
        card["xgi90"] = season["xgi_per90"]
        card["xgi90_recent"] = recent_xgi
        card["goals_minus_xg"] = season["goals_minus_xg"]
        set_pieces = _set_pieces(player)
        if set_pieces:
            card["set_pieces"] = set_pieces
    if is_defensive(position) and club is not None:
        card["club_xga_pg"] = club.xga_pg
        card["club_conceded_pg"] = club.conceded_pg
        card["club_clean_sheet_pct"] = club.clean_sheet_pct
    if position == 1:
        card["saves_per_app"] = _saves(recent_rows)
    else:
        card["def_con_hit_pct"] = _def_con_rate(position, recent_rows)
    card["fixtures"] = fixtures
    card["signals"] = signals(position, season, recent_xgi, minutes, recent_rows, fixtures, player)
    return card


def signals(
    position: int,
    season: dict[str, Any],
    recent_xgi: float | None,
    minutes: list[int],
    recent_rows: list[dict[str, Any]],
    fixtures: list[dict[str, Any]],
    player: dict[str, Any],
) -> list[str]:
    found: list[str] = []
    if _flagged(player):
        found.append("flagged")
    if len(minutes) >= 4:
        short = [value < 60 for value in minutes]
        if all(value >= NAILED_MINUTES for value in minutes[:4]):
            found.append("nailed")
        elif sum(short[:4]) >= 2:
            found.append("losing_minutes")
        # One short match is a knock or a rest. Two in six is a pattern.
        elif sum(short) >= 2:
            found.append("rotation_risk")
    if position != 1:
        direction = trend(recent_xgi, season["xgi_per90"])
        # A ratio on tiny rates is noise, so a defender with no threat is never "rising".
        if direction in {"rising", "falling"} and max(recent_xgi or 0, season["xgi_per90"] or 0) >= 0.2:
            found.append(f"chances_{direction}")
        read = finishing_read(season["goals_minus_xg"], season["xg"])
        if read in {"scoring_above_xg", "scoring_below_xg"}:
            found.append(read)
        if player.get("penalties_order") == 1:
            found.append("on_penalties")
    last = [int(row.get("total_points") or 0) for row in recent_rows[:4]]
    if len(last) == 4 and max(last) <= BLANK_POINTS:
        found.append("four_blanks_running")
    window = [match["read"] for line in fixtures[:3] for match in line["matches"]]
    if window.count("good") >= 2:
        found.append("good_run_next3")
    if window.count("hard") >= 2:
        found.append("hard_run_next3")
    found.extend(f"blank_gw{line['gw']}" for line in fixtures if not line["matches"])
    found.extend(f"double_gw{line['gw']}" for line in fixtures if len(line["matches"]) > 1)
    return found


@dataclass(frozen=True)
class Shortlisted:
    player: dict[str, Any]
    leads_on: list[str]


def shortlist(
    pool: list[dict[str, Any]],
    recent: dict[int, dict[str, Any]],
    clubs: dict[int, ClubStrength],
    fixtures: dict[int, list[dict[str, Any]]],
    *,
    limit: int,
) -> list[Shortlisted]:
    """Candidates ranked on several separate measures, not on one blended score.

    Each player gets a rank on every measure that matters for the position. The list is ordered by
    the average rank, and leads_on names the measures where the player is in the top five.
    """
    usable = [row for row in pool if int(row.get("minutes") or 0) >= MIN_POOL_MINUTES]
    if not usable:
        return []
    defensive = is_defensive(int(usable[0]["position_id"]))

    def recent_minutes(row: dict[str, Any]) -> float:
        return float(recent.get(int(row["id"]), {}).get("minutes") or 0)

    def recent_xgi(row: dict[str, Any]) -> float:
        totals = recent.get(int(row["id"]), {})
        xgi = float(totals.get("expected_goals") or 0) + float(totals.get("expected_assists") or 0)
        return per90(xgi, int(totals.get("minutes") or 0)) or 0.0

    def fixture_score(row: dict[str, Any]) -> float:
        value = {"good": 1.0, "average": 0.5, "hard": 0.0, "unknown": 0.5}
        lines = fixtures.get(int(row["id"]), [])[:3]
        return sum(value[match["read"]] for line in lines for match in line["matches"])

    def club_defence(row: dict[str, Any]) -> float:
        club = clubs.get(int(row["team_id"]))
        return -float(club.defence_rank) if club else -float(LEAGUE_SIZE)

    measures: dict[str, Callable[[dict[str, Any]], float]] = {
        "points_per_game": lambda row: float(row.get("points_per_game") or 0),
        "form": lambda row: float(row.get("form") or 0),
        "secure_minutes": recent_minutes,
        "fixtures_next3": fixture_score,
    }
    if defensive:
        measures["club_defence"] = club_defence
    if int(usable[0]["position_id"]) != 1:
        measures["recent_xgi"] = recent_xgi
        measures["season_xgi"] = lambda row: season_profile(row)["xgi_per90"] or 0.0

    ranks: dict[int, dict[str, int]] = {int(row["id"]): {} for row in usable}
    for name, measure in measures.items():
        values = {int(row["id"]): measure(row) for row in usable}
        for player_id, value in values.items():
            ranks[player_id][name] = 1 + sum(1 for other in values.values() if other > value)
    ordered = sorted(usable, key=lambda row: (sum(ranks[int(row["id"])].values()), int(row["id"])))
    return [
        Shortlisted(row, [name for name, place in ranks[int(row["id"])].items() if place <= 5])
        for row in ordered[:limit]
    ]


def _flagged(player: dict[str, Any]) -> bool:
    chance = player.get("chance_of_playing_next_round")
    return player.get("status") not in {"a", None, ""} or (chance is not None and int(chance) < 100)


def _set_pieces(player: dict[str, Any]) -> list[str]:
    duties = (
        ("penalties", "penalties_order"),
        ("corners", "corners_and_indirect_freekicks_order"),
        ("free_kicks", "direct_freekicks_order"),
    )
    return [name for name, key in duties if player.get(key) == 1]


def _def_con_rate(position: int, rows: list[dict[str, Any]]) -> int | None:
    threshold = DC_THRESHOLD.get(position)
    played = [row for row in rows if int(row.get("minutes") or 0) > 0]
    if threshold is None or not played:
        return None
    hits = sum(1 for row in played if int(row.get("defensive_contribution") or 0) >= threshold)
    return rate(hits, len(played))


def _saves(rows: list[dict[str, Any]]) -> float | None:
    played = [row for row in rows if int(row.get("minutes") or 0) > 0]
    if not played:
        return None
    return round(sum(int(row.get("saves") or 0) for row in played) / len(played), 1)
