"""Short rule cards. The model must quote these, not invent the scoring system."""

from __future__ import annotations

RULES_VERSION = "2026-27-d"
LAST_VERIFIED = "2026-12-26"

TOPICS: dict[str, str] = {
    "squad": (
        "A squad is 15 players: 2 goalkeepers, 5 defenders, 5 midfielders and 3 forwards. "
        "The budget is £100.0m. At most 3 players from one club. "
        "You pick 11 starters. A formation needs at least 1 goalkeeper, 3 defenders, 2 midfielders and 1 forward."
    ),
    "transfers": (
        "One free transfer is added each gameweek and they can be saved, up to a maximum of 5. "
        "At 5, a transfer that is not used is lost, because next week is still 5. "
        "Saved free transfers are kept when a Wildcard or Free Hit is played. "
        "Each transfer beyond the free ones costs 4 points, taken from the gameweek score. "
        "Selling price can be below the current price after a fall. "
        "Budget uses the selling price of the player going out, not the price you paid."
    ),
    "hits": (
        "A hit is −4 points per extra transfer. "
        "It is worth taking to replace a starter who will not play, or for a clear upgrade you will keep for several "
        "gameweeks. It is not worth taking for a slight upgrade or a player who will sit on the bench."
    ),
    "chips": (
        "Each half of the season (gameweeks 1–19 and 20–38) has its own Wildcard, Free Hit, Bench Boost and Triple Captain. "
        "Wildcard and Free Hit allow unlimited transfers for that week. A Free Hit squad reverts afterwards. "
        "Bench Boost scores your bench. Triple Captain triples the captain. "
        "The right week depends on blanks, doubles, who is nailed and what the squad needs, so it is a judgement."
    ),
    "deadlines": (
        "The gameweek deadline is the first kickoff. After it, transfers and chips apply to the next gameweek. "
        "FPLBud will not tell you to make a change for a deadline that has already passed."
    ),
    "prices": (
        "Prices are in tenths of a million internally and shown as £m to one decimal. "
        "Price-rise lists are pressure signals, not confirmed changes."
    ),
    "ratings": (
        "FPLBud does not forecast points. It judges each player the way a manager would, on separate questions: is he "
        "fit and starting, how good are his chances (xG and xA per 90, penalties), what has he returned over the "
        "season, how strong is the opponent, is he at home, and for goalkeepers and defenders how good his own "
        "club's defence is. Each gets a grade from 1 to 5 with the evidence beside it, and together they give a tier: "
        "great, good, fair, weak or out. "
        "The weights were set on five past seasons and checked on seasons left out of the setting. What held up: "
        "goalkeepers and defenders are decided by the opponent's attack and their own club's defence, and being at "
        "home helps. How many saves a goalkeeper makes and how much bonus a player has had did not help to pick him. "
        "Midfielders and forwards are decided by xG and xA per 90, then points per game, then the opponent's defence "
        "and being at home. Points in the last five matches add nothing once those are known. "
        "A tier compares players. It does not say how many points anyone will score."
    ),
}


def explain(topic: str) -> dict[str, str] | None:
    text = TOPICS.get(topic)
    if text is None:
        return None
    return {
        "topic": topic,
        "text": text,
        "rules_version": RULES_VERSION,
        "last_verified": LAST_VERIFIED,
    }
