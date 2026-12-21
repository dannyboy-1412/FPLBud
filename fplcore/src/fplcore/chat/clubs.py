"""Exact club name, short code, and alias matching. No substring matches."""

from __future__ import annotations

from dataclasses import dataclass

from fplcore.chat.names import fold

# Folded aliases that are not the stored name or short code. Values are folded names.
TEAM_ALIASES = {
    "toon": "newcastle",
    "newcastle united": "newcastle",
    "magpies": "newcastle",
    "tottenham": "spurs",
    "tottenham hotspur": "spurs",
    "manchester city": "man city",
    "manchester united": "man utd",
    "man united": "man utd",
    "nottingham forest": "nott'm forest",
    "nottm forest": "nott'm forest",
    "forest": "nott'm forest",
    "wolverhampton": "wolves",
    "wolverhampton wanderers": "wolves",
    "villa": "aston villa",
    "palace": "crystal palace",
    "hammers": "west ham",
    "west ham united": "west ham",
    "leeds united": "leeds",
    "brighton and hove albion": "brighton",
    "bees": "brentford",
    "cottagers": "fulham",
    "gunners": "arsenal",
}


@dataclass(frozen=True)
class ClubRecord:
    team_id: int
    name: str
    short_name: str
    code: int = 0


def resolve_club(query: str, clubs: list[ClubRecord]) -> list[ClubRecord]:
    """Clubs whose name or short code equals the query, after aliases. Exact only."""
    needle = fold(query).strip()
    if len(needle) < 2:
        return []
    targets = {needle}
    alias = TEAM_ALIASES.get(needle)
    if alias:
        targets.add(fold(alias))
    found: list[ClubRecord] = []
    for club in clubs:
        names = {fold(club.name), fold(club.short_name)}
        if names & targets:
            found.append(club)
    return found
