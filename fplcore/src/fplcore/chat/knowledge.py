"""Short rule cards. The model must quote these, not invent the scoring system."""

from __future__ import annotations

RULES_VERSION = "2026-27-b"
LAST_VERIFIED = "2026-10-12"

TOPICS: dict[str, str] = {
    "squad": (
        "A squad is 15 players: 2 goalkeepers, 5 defenders, 5 midfielders and 3 forwards. "
        "The budget is £100.0m. At most 3 players from one club. "
        "You pick 11 starters. A formation needs at least 1 goalkeeper, 3 defenders, 2 midfielders and 1 forward."
    ),
    "transfers": (
        "A free transfer can be saved, up to a maximum of 5. "
        "Each transfer beyond the free ones costs 4 points, taken from the gameweek score. "
        "Selling price can be below the current price after a fall. "
        "Budget uses the selling price of the player going out, not the price you paid."
    ),
    "hits": (
        "A hit is −4 points per extra transfer. "
        "FPLBud only suggests a hit when the projected gain clears that cost with a margin. "
        "The margin is a model setting, not a guarantee."
    ),
    "chips": (
        "Each half of the season (gameweeks 1–19 and 20–38) has its own Wildcard, Free Hit, Bench Boost and Triple Captain. "
        "Wildcard and Free Hit allow unlimited transfers for that week. A Free Hit squad reverts afterwards. "
        "Bench Boost scores your bench. Triple Captain triples the captain. "
        "Chip timing in FPLBud is a heuristic, not a solved plan."
    ),
    "deadlines": (
        "The gameweek deadline is the first kickoff. After it, transfers and chips apply to the next gameweek. "
        "FPLBud will not tell you to make a change for a deadline that has already passed."
    ),
    "prices": (
        "Prices are in tenths of a million internally and shown as £m to one decimal. "
        "Price-rise lists are pressure signals, not confirmed changes."
    ),
    "projections": (
        "FPLBud scores each player on form, fixture difficulty, home or away, expected goal involvement (xGI), "
        "value for money, minutes security and price trend. "
        "Form uses FPL form blended with an EWMA of up to 5 appearances in the previous 5 gameweeks. "
        "Fixture ease is FDR blended 50/50 with the opponent's recent xG over up to the last 6 finished matches, "
        "shrunk with a 3-match league prior; fewer matches when a club has not played six. "
        "Defenders and goalkeepers use the opponent's xG for; attackers use xG against. "
        "xGI uses the previous 5 gameweeks blended 60/40 with the season rate, shrunk toward the position. "
        "Minutes security is the last 6 matches as a fraction of a match, not minutes on the pitch. "
        "Your weights blend those scores into a rating S. Points are "
        "fixture_count × availability × minutes_share × (1 + 6 × S). "
        "minutes_share is that 0 to 1 fraction; projected_minutes is the share times 90. "
        "A player with no minutes this season projects zero. "
        "The published total is not an FPL scoring card (appearance + goals + clean sheet + bonus). "
        "For a goalkeeper or defender, a Poisson clean-sheet chance from the opponent's attacking xG "
        "feeds the fixture score; fixture_points is that component's share of the total, not extra points. "
        "A blank gameweek projects zero and a double gameweek counts both fixtures. "
        "It is a model estimate, not a prediction. "
        "last_verified on this card is when this rules text was checked, not when the live numbers were computed. "
        "Use get_player for the live breakdown."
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
