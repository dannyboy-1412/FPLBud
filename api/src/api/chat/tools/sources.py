"""The only sites the news search may read. Anyone can publish FPL tips, so an unknown blog never reaches an answer.

A page the user links is different: read_link opens it because they asked, and the answer names the site.
Update CLUBS when promoted clubs change.
"""

from __future__ import annotations

# Newsrooms that report team news first hand.
NEWSROOMS = (
    "bbc.co.uk",
    "bbc.com",
    "skysports.com",
    "theguardian.com",
    "telegraph.co.uk",
    "theathletic.com",
    "nytimes.com",  # The Athletic is published here.
    "reuters.com",
    "apnews.com",
    "espn.com",
    "espn.co.uk",
)
# Official, or established FPL and injury specialists with named writers.
FPL_SITES = (
    "premierleague.com",
    "fantasyfootballscout.co.uk",
    "fantasyfootballhub.co.uk",
    "premierinjuries.com",
)
# The official site of every 2026/27 Premier League club.
CLUBS = (
    "arsenal.com",
    "avfc.co.uk",
    "afcb.co.uk",
    "brentfordfc.com",
    "brightonandhovealbion.com",
    "chelseafc.com",
    "ccfc.co.uk",
    "cpfc.co.uk",
    "evertonfc.com",
    "fulhamfc.com",
    "wearehullcity.co.uk",
    "itfc.co.uk",
    "leedsunited.com",
    "liverpoolfc.com",
    "mancity.com",
    "manutd.com",
    "newcastleunited.com",
    "nottinghamforest.co.uk",
    "tottenhamhotspur.com",
    "safc.com",
)
RESPECTED = (*NEWSROOMS, *FPL_SITES, *CLUBS)


def is_respected(site: str) -> bool:
    """Whether a host is one of these sites or a part of one, such as feeds.bbc.co.uk."""
    host = site.lower().rstrip(".")
    return any(host == known or host.endswith(f".{known}") for known in RESPECTED)
