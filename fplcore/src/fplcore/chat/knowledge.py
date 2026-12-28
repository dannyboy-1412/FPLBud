"""Short rule cards. The model must quote these, not invent the scoring system."""

from __future__ import annotations

RULES_VERSION = "2026-27-g"
LAST_VERIFIED = "2026-12-27"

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
        "When you sell a player who has risen, you keep half of the rise, rounded down to £0.1m. A fall is taken in full. "
        "Budget uses the selling price of the player going out, not the price you paid."
    ),
    "hits": (
        "A hit is −4 points per extra transfer. "
        "It is worth taking to replace a starter who will not play, or for a clear upgrade you will keep for several "
        "gameweeks. It is not worth taking for a slight upgrade or a player who will sit on the bench."
    ),
    "chips": (
        "Each half of the season (gameweeks 1–19 and 20–38) has its own Wildcard, Free Hit, Bench Boost and Triple Captain. "
        "A chip not used in its half is lost, and only one chip can be played in a gameweek. "
        "Wildcard and Free Hit allow unlimited transfers for that week. A Free Hit squad reverts afterwards. "
        "Bench Boost scores your bench. Triple Captain triples the captain. "
        "The right week depends on blanks, doubles, who is nailed and what the squad needs, so it is a judgement."
    ),
    "deadlines": (
        "The gameweek deadline is 90 minutes before the first kickoff of the gameweek. After it, transfers and chips apply to the next gameweek. "
        "FPLBud will not tell you to make a change for a deadline that has already passed."
    ),
    "prices": (
        "Prices are in tenths of a million internally and shown as £m to one decimal. "
        "A price moves by £0.1m at a time, overnight, when enough managers buy or sell a player. FPL does not publish the "
        "exact rule. When you sell a player who has risen since you bought him, you keep half of the rise, rounded down "
        "to £0.1m, so a rise of £0.1m earns nothing and £0.2m earns £0.1m. A fall is taken in full. "
        "Price-rise lists are pressure signals, not confirmed changes."
    ),
    "scoring": (
        "Playing: 1 point for under 60 minutes, 2 points for 60 or more. "
        "Goal: goalkeeper 10, defender 6, midfielder 5, forward 4. Assist: 3. "
        "Clean sheet with 60 minutes played: goalkeeper or defender 4, midfielder 1, forward 0. "
        "Every 3 saves: 1. Penalty save: 5. Penalty miss: -2. "
        "Every 2 goals conceded by a goalkeeper or defender: -1. "
        "Yellow card: -1. Red card: -3. Own goal: -2. "
        "Defensive contribution: 2 points a match, once only. A defender needs 10 clearances, blocks, interceptions "
        "and tackles combined. A midfielder or forward needs 12, and ball recoveries count for them too. "
        "Goalkeepers do not get it. "
        "Bonus: the three players with the highest score in the Bonus Points System (BPS) in a match get 3, 2 and 1. "
        "BPS adds up what a player did, such as goals, assists, saves, tackles and passing, and takes points off for "
        "errors and cards. Players level on BPS share the higher bonus. "
        "The captain's points are doubled, or tripled with Triple Captain."
    ),
    "substitutions": (
        "When a starter plays no minutes in the gameweek, a bench player who did play comes in automatically once the "
        "gameweek's matches are over. The bench is used in the order you set. A bench player is skipped if he would "
        "break the formation, which needs at least 3 defenders, 2 midfielders and 1 forward. A goalkeeper is only replaced by the bench "
        "goalkeeper. A starter who played even one minute is not replaced. "
        "If the captain plays no minutes, the vice-captain gets the armband. If neither plays, no score is doubled. "
        "You cannot make substitutions yourself after the deadline."
    ),
    "app": (
        "FPLBud has two main pages, Chat and Team. Team shows the squad score and the squad on a pitch, where the user "
        "can edit the lineup. For a suggested eleven, transfers or player insights, ask in Chat. "
        "Settings, in the account menu, has the default horizon and most transfer hits for plans, a light or dark look, "
        "the linked FPL team, sign out and delete account. It also lists the preferences saved from chat, each with a "
        "Remove button, and has Clear chat history. One chat can be deleted from the list of chats. "
        "To link a team, enter the public FPL team ID, the number in the address of the Points page on the FPL site. "
        "To change a team that is already linked, use Change team under Account in Settings, enter the other team ID and "
        "confirm it. The new team replaces the old one. "
        "FPLBud reads the lineup FPL published at the last deadline. For changes made since, use Edit lineup on the Team page, "
        "or the Send to FPLBud bookmark under Update from FPL in one click. "
        "FPLBud never asks for the FPL password and cannot change anything on the FPL site: the user makes transfers, "
        "lineup changes and chip plays there."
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
