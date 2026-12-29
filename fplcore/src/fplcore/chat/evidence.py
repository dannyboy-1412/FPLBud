"""What an advice turn has looked at, and the challenge its answer has to survive.

The model decides its own reads. This module notices when the user wants a decision, works out which
kinds of evidence are still missing, and writes a brief: the gaps, and the questions the answer must
survive. The model gets it with its first lookups, before it writes, so it writes the answer once. A draft
is only held back when evidence is still missing, or when no brief was given because nothing was looked up.
A plain lookup never triggers any of this.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Literal

from fplcore.chat.types import ToolCall, ToolResult
from fplcore.constants import MAX_FREE_TRANSFERS

Decision = Literal["draft", "replacement", "transfers", "captain", "chips", "squad", "player"]
Lens = Literal["whole_team", "options", "minutes", "chances", "opponents", "calendar", "news"]

REVIEW_MARK = "[REVIEW BEFORE SENDING]"
BRIEF_MARK = "[BEFORE YOU ANSWER]"

# When a turn touches more than one kind, the first one here decides the questions it must survive.
_PRIORITY: tuple[Decision, ...] = ("draft", "replacement", "chips", "transfers", "captain", "squad", "player")
_DECISION_TOOLS: dict[str, Decision] = {
    "draft_full_squad": "draft",
    "evaluate_transfers": "transfers",
    "scout_targets": "transfers",
    "get_captain_options": "captain",
    "get_best_lineup": "squad",
    "review_my_squad": "squad",
}
_DECISION_SKILLS: dict[str, Decision] = {
    "transfers": "transfers",
    "captaincy": "captain",
    "chips": "chips",
    "squad_review": "squad",
    "rank_strategy": "squad",
    "player_scouting": "player",
}
# Reports a manager only asks for to judge a player. A bare fact asked for in passing is let through.
_VERDICT_TOOLS = frozenset({"analyse_player", "compare_players"})

_PLAYING = frozenset[Lens]({"minutes", "chances", "opponents"})
_LENSES: dict[str, frozenset[Lens]] = {
    "scout_my_squad": _PLAYING,
    "scout_targets": _PLAYING | {"options"},
    "draft_full_squad": _PLAYING | {"whole_team", "calendar"},
    "get_captain_options": _PLAYING,
    "analyse_player": _PLAYING,
    "compare_players": _PLAYING,
    "evaluate_transfers": _PLAYING,
    "get_player": frozenset({"minutes"}),
    "rank_players": frozenset({"chances"}),
    "analyse_matchup": frozenset({"opponents"}),
    "get_team_stats": frozenset({"opponents"}),
    "get_fixtures": frozenset({"calendar"}),
    "review_my_squad": frozenset({"calendar"}),
    "search_news": frozenset({"news"}),
}
_NEEDED: dict[Decision, tuple[Lens, ...]] = {
    "draft": ("whole_team", "news"),
    "replacement": ("options", "news"),
    "transfers": ("minutes", "chances", "opponents", "news"),
    "captain": ("minutes", "chances", "opponents", "news"),
    "chips": ("minutes", "chances", "opponents", "calendar", "news"),
    "squad": ("minutes", "chances", "opponents", "news"),
    "player": ("minutes", "chances", "opponents", "news"),
}
_SOURCE: dict[Decision, str] = {
    "draft": "Use draft_full_squad.",
    "replacement": "Use scout_targets with replacing_id.",
    "transfers": "Use scout_my_squad for the squad and scout_targets for who could come in.",
    "captain": "Use get_captain_options.",
    "chips": "Use scout_my_squad.",
    "squad": "Use scout_my_squad.",
    "player": "Use analyse_player for one player or compare_players for several.",
}
_GAPS: dict[Lens, str] = {
    "whole_team": "The team: you have not built the 15 they asked for. Use draft_full_squad.",
    "options": (
        "Options: you have not looked up who could come in. Use scout_targets with replacing_id set to the player "
        "going out."
    ),
    "minutes": "Minutes and role: you have not checked who is nailed and who is being rotated.",
    "chances": "Chances: you have not checked xG, xA, set pieces or finishing against xG.",
    "opponents": "Opponents: you have not checked how good the next opponents really are.",
    "calendar": "Calendar: you have not checked which clubs blank or double. Use get_fixtures with view ticker.",
    "news": (
        "News: you have not searched for team news. Search once, for the player the decision rests on "
        "or for a flagged starter."
    ),
}

_REASON = (
    "Is every reason a footballing one: minutes, role, chances, set pieces, the opponent, news? "
    "\"He is rated higher\" is not a reason. Say what makes him better."
)
_COUNTER = "What is the best argument against your call? Name it in the answer and say why it loses."
_ONE_HAUL = (
    "Are you chasing one big score? Take his best match away and see whether the chances and minutes still make "
    "the case. If they do not, he is not in form."
)
_KEEPERS = (
    "Have you compared the two goalkeepers on their opponents' attacks and their own clubs' defences? The one with "
    "the kinder match starts. Being busy is not a reason to pick a goalkeeper."
)
_CHALLENGES: dict[Decision, tuple[str, ...]] = {
    "draft": (
        "They asked for a team. Is the whole team there: all 15 names with prices, the eleven, the bench in order, the "
        "captain, the vice, the total cost and the money left?",
        "Does the answer open with the team? If you would play the chip another week or use transfers, that is one "
        "sentence after the team. It never replaces the team, and it is never the opening line.",
        "Does the squad match the last draft_full_squad result exactly? If you want a different player, call it again.",
        "Is anyone in it injured, suspended or about to lose his place? Call it again without him.",
        "Have you said why the four or five most important picks are in, on minutes, chances and opponents?",
    ),
    "replacement": (
        "They asked who could come in. Does the answer open with the player you would buy, then give two to four more "
        "real options? Keeping him or rolling the transfer is never the opening line. If you would hold, that is one or "
        "two sentences at the end.",
        "Have you covered his own club? Name the team-mate worth buying, or say in one line that none of them plays "
        "regularly.",
        "Does each option have his price, his minutes and the reason he is on the list? Name the rotation risks.",
        "Have you made the honest case for the move: what the player going out costs, how long he has gone without a "
        "return, and what the money saved is worth?",
        _REASON,
        _ONE_HAUL,
    ),
    "transfers": (
        _REASON,
        "Take each move alone. Drop any you could not defend to a rival manager.",
        "Does the player going out actually start? If he sits on the bench, the move gains almost nothing.",
        "Is a better player already on the bench? Starting him costs nothing, so say it first.",
        _KEEPERS,
        _ONE_HAUL,
        "Are you selling a good player on a short bad run, or buying one whose goals are well above his xG?",
        "How many transfers do you keep, and what are they for? Spare transfers are not a reason to use them. But "
        "if a second starter is a real problem, say so and fix him too.",
        "Has every move you recommend been checked together, in one evaluate_transfers call?",
        _COUNTER,
    ),
    "captain": (
        _REASON,
        "Who is most likely to score 10 or more, on chances, penalties and the opponent? A defender or a goalkeeper "
        "is almost never the answer.",
        _ONE_HAUL,
        "If you are going against the captain most managers will pick, is the case strong enough for the risk?",
        _COUNTER,
    ),
    "chips": (
        "Which week is the chip for, and what do the blanks and doubles say about it? Name the week you are "
        "comparing it with.",
        "Would transfers do the same job? A chip should do what transfers cannot.",
        "Who in the squad would actually gain from it, on minutes, chances and opponents?",
        "When does the chip expire, and what is lost by waiting?",
        _COUNTER,
    ),
    "squad": (
        _REASON,
        "Is the biggest problem you name really the biggest: minutes, chances or a hard run, and not one bad score?",
        "Is a better player already on the bench?",
        _KEEPERS,
        "Have you said what to do first, and what can wait?",
        _COUNTER,
    ),
    "player": (
        _REASON,
        "Is there a clear verdict: buy, keep, sell, wait or avoid, and for how many gameweeks?",
        "Better than whom? Judge him against a real alternative at his price, or against the player he replaces.",
        _ONE_HAUL,
        _COUNTER,
    ),
}

_AT_THE_CAP = (
    "At the transfer cap a roll throws one away, and so does \"don't buy him\" when nothing else is bought. Say so in "
    "the answer, with a better use for it if you have seen one. If you say roll, have you scouted replacements for at least "
    "two of the weakest starters, in different positions? If not, do it now with scout_targets."
)

# Wording that always asks for a judgement.
_STRONG = re.compile(
    r"\b(should (i|we)|shall i|would you|do you (think|rate|like|recommend)|recommend|suggest|advice|advise|thoughts on"
    r"|worth (it|buying|a|having|getting|keeping|selling)|best|better|who (to|do i))\b",
    re.IGNORECASE,
)
# Wording that usually does, unless the sentence is plainly after a fact.
_ADVICE = re.compile(
    r"\b(worth|buy|buying|sell|selling|ship|get rid|bring(ing)? in|swap|replace|upgrade|downgrade|keep|hold|drop"
    r"|bench|start|which one|good (pick|option|shout)|vs|versus|or|trust|punt|differential|essential|trap|captain"
    r"|triple|wildcard|free hit|chip|transfers?|rate)\b",
    re.IGNORECASE,
)
_FACT = re.compile(
    r"^\W*(how (many|much|often|long|old|does|did|do .+ work)|when|where|what|what['’]s|who['’]s|who (is|was|are|has|had|did)"
    r"|(is|are) .{2,40} (fit|injured|suspended|flagged|available|home|away)|did|has|have|had|show|list|explain|tell me)\b",
    re.IGNORECASE,
)
# FPL decisions that need evidence even when the model answered without reading anything.
_FPL_DECISION: tuple[tuple[Decision, re.Pattern[str]], ...] = (
    ("chips", re.compile(r"\b(wildcard|free hit|bench boost|triple captain|chips?)\b", re.IGNORECASE)),
    ("captain", re.compile(r"\b(captain|armband|vice)\b", re.IGNORECASE)),
    ("transfers", re.compile(r"\b(transfers?|sell|buy|bring in|replace|swap|hit)\b", re.IGNORECASE)),
    ("squad", re.compile(r"\b(bench|line-?up|starting (xi|11|eleven)|my (?:(?:gw|gameweek) ?\d+ )?(team|squad))\b", re.IGNORECASE)),
)


# "Build me a wildcard team". Asking whether to play the chip, or for a view on a draft, is something else.
_CHIP = r"(?:wild\s?cards?|wc|free\s?hit|fh)"
_TEAM = r"(?:team|squad|draft|side|eleven|xi|15|fifteen)"
_BUILD = (
    r"(?:build|make|give|draft|create|pick|choose|select|show|suggest|recommend|design|put together|need|want|what|who|best"
    r"|complete|full|whole|entire)"
)
_WANTS_TEAM = re.compile(
    rf"\b{_BUILD}\b[^.?!]{{0,60}}(?:\b{_CHIP}\b[^.?!]{{0,30}}\b{_TEAM}\b|\b{_TEAM}\b[^.?!]{{0,30}}\b(?:{_CHIP}|from scratch)\b)"
    rf"|^\W*(?:my )?{_CHIP} {_TEAM}\W*(?:please\W*)?$",
    re.IGNORECASE,
)
_ABOUT_A_TEAM = re.compile(
    r"^\W*(?:should i|would you|do you|does|did|is|are|was|rate|review|when|do i|will|why|how|which week|what (?:week|gameweek|makes))\b",
    re.IGNORECASE,
)


def asks_for_a_team(question: str) -> bool:
    """Whether the words ask for a whole Wildcard or Free Hit team to be built."""
    return bool(_WANTS_TEAM.search(question)) and not _ABOUT_A_TEAM.match(question)


# Clear requests for a name to buy in a player's place, such as "find me a replacement for Gabriel". The list is
# short on purpose. A question it misses is still answered as a transfer or player question, as it always was.
_WANTS_REPLACEMENT = re.compile(
    r"\b(?:replacements?|alternatives?) (?:for|to)\b"
    r"|\b(?:find|suggest|recommend|give|show|need|want|looking for)\b.{0,40}\breplacements?\b"
    r"|^\W*[\w'’.-]+(?: [\w'’.-]+){0,2} replacements?\W*$"
    r"|\bwho (?:should|can|could|do|would) (?:i|we) (?:replace|swap)\b"
    r"|\bwho (?:should|can|could|would) replace\b"
    r"|\bwho (?:should|can|could|do|would) (?:i|we) (?:get|buy|bring in|sign|transfer in)\b.{0,40}\b(?:instead of|in place of)\b"
    r"|\bhow (?:do|should|can|would) (?:i|we) replace\b"
    r"|\b(?:replace|swap|sell)\b.{0,40}\b(?:with|for) whom?\b"
    r"|\b(?:want to|like to|need to|looking to|help me) replace\b(?!.* with (?!some|another|a ))",
    re.IGNORECASE,
)
_ABOUT_A_REPLACEMENT = re.compile(
    r"^\W*(?:(?:hi|hey|hello|so|and|but|ok|okay)\W+)*(?:should (?:i|we)|would|do (?:you think|i need|we need)|does|did|was|were"
    r"|why|how (?:many|much|long|often|does|did)|when|(?:is|are)(?! there))\b",
    re.IGNORECASE,
)
# Whether to sell him at all, wherever it comes in the message. "Who should I replace him with?" is not that.
_WHETHER_TO_SELL = re.compile(
    r"(?<!who )(?<!whom )(?<!how )\b(?:(?:should|shall|can|could|do|would) (?:i|we)|(?:i|we) should) "
    r"(?:just |really |now )?(?:sell|replace|swap|ship|drop|keep|hold|get rid)\b|\bor (?:not|(?:just )?(?:keep|hold|stick))\b",
    re.IGNORECASE,
)
# The armband, a chip, a hit, the eleven and a verdict on the squad each have their own questions to answer.
_NOT_A_PURCHASE = re.compile(
    r"\b(?:captain\w*|skipper|armband|band|vice|tc|wild\s?card|wc|free\s?hit|fh|bench boost|bb|chips?|line-?up)\b"
    r"|\b(?:rate|review|check|analyse|analyze) (?:my|this|the) (?:team|squad|side|draft)\b"
    r"|\balternatives? to (?:taking |using |doing )?(?:a |an |the |another )?(?:-?\d+|(?:points? )?hits?|roll\w*|transfers?)\b",
    re.IGNORECASE,
)


def asks_for_a_replacement(question: str) -> bool:
    """Whether the words ask who to buy in a player's place, and not whether to sell him."""
    if _WHETHER_TO_SELL.search(question) or _NOT_A_PURCHASE.search(question):
        return False
    return any(
        _WANTS_REPLACEMENT.search(clause) and not _ABOUT_A_REPLACEMENT.match(clause)
        for clause in re.split(r"[.?!;,\n]+\s*", question)
    )


def asks_for_advice(question: str) -> bool:
    """Whether the words ask for a judgement and not a fact."""
    return bool(_STRONG.search(question)) or (bool(_ADVICE.search(question)) and not _FACT.match(question))


def decision_kind(
    ran: Iterable[tuple[ToolCall, ToolResult]],
    question: str = "",
    *,
    names_player: bool = False,
    has_history: bool = False,
) -> Decision | None:
    """The kind of advice this turn is building, or None for a lookup.

    The tools it used say most of it. The question settles the rest: a player report read to give a fact is a
    lookup, and a quick look at a player to answer "should I buy him" is not. A follow-up that needed no
    reads is left alone when earlier lookups are still in the thread.
    """
    calls = list(ran)
    if asks_for_a_team(question):
        return "draft"
    # Without a player going out there is nobody to replace: "I need replacements" is a question about the squad.
    if (names_player or re.search(r"\b(?:him|her)\b", question, re.IGNORECASE)) and asks_for_a_replacement(question):
        return "replacement"
    advice = asks_for_advice(question)
    fact = not advice and bool(_FACT.match(question))
    found: set[Decision] = set()
    for call, result in calls:
        if not result.ok:
            continue
        if call.name == "load_skill":
            kind = _DECISION_SKILLS.get(str((call.arguments or {}).get("name") or ""))
        elif call.name in _VERDICT_TOOLS:
            kind = None if fact else "player"
        elif fact and call.name == "scout_targets" and (call.arguments or {}).get("player_ids"):
            kind = None  # Named players looked up for one figure, such as ownership.
        else:
            kind = _DECISION_TOOLS.get(call.name)
        if kind is not None:
            found.add(kind)
    if not found and advice and (calls or not has_history):
        named = next((kind for kind, words in _FPL_DECISION if words.search(question)), None)
        if named is not None and (names_player or calls or named != "transfers"):
            found.add("player" if names_player and named == "transfers" else named)
        elif names_player:
            found.add("player")
    return next((kind for kind in _PRIORITY if kind in found), None)


def missing_lenses(
    kind: Decision,
    ran: Iterable[tuple[ToolCall, ToolResult]],
    *,
    has_tool: Callable[[str], bool] = lambda name: True,
) -> list[Lens]:
    """Evidence this decision needs, can be read here, and has not been read."""
    seen: set[Lens] = set()
    for call, result in ran:
        # A search that failed was still tried. Asking again would only spend the turn.
        if result.ok or call.name == "search_news":
            seen |= _LENSES.get(call.name, frozenset())
    readable = {lens for name, lenses in _LENSES.items() if has_tool(name) for lens in lenses}
    return [lens for lens in _NEEDED[kind] if lens not in seen and lens in readable]


def _gap_lines(kind: Decision, missing: list[Lens]) -> list[str]:
    lines = [f"- {_GAPS[lens]}" for lens in missing]
    if any(lens in _PLAYING for lens in missing):
        lines.append(f"- {_SOURCE[kind]}")
    return lines


def _question_lines(kind: Decision, free_transfers: int | None) -> list[str]:
    lines = [f"- {question}" for question in _CHALLENGES[kind]]
    if kind == "transfers" and free_transfers is not None and free_transfers >= MAX_FREE_TRANSFERS:
        lines.append(f"- {_AT_THE_CAP}")
    lines.append("- Does every figure you quote match what you read? \"At least 80 minutes\" must be true of every match.")
    return lines


def brief_message(kind: Decision, missing: list[Lens], *, free_transfers: int | None = None) -> str:
    """The same challenge as the review, given with the first lookups so that no draft is thrown away."""
    lines = [BRIEF_MARK, "The manager wants a decision. A top-10k manager would challenge your answer, so prepare for it now."]
    if missing:
        lines.append("Evidence you have not looked at. Get it before you answer:")
        lines.extend(_gap_lines(kind, missing))
    lines.append("Questions the answer has to survive:")
    lines.extend(_question_lines(kind, free_transfers))
    lines.append(
        "If a question needs a lookup, make it first. Ask for everything you can in one round: check a move and search "
        "the news on the player coming in together. When the evidence is in, plan the answer and test the plan on every "
        "question above, as if a rival had written it. Check that its figures agree with each other, above all prices, "
        "the bank and minutes. Then write the complete final answer once, with every part the answer format asks for "
        "and the figures behind each reason. The manager reads what you write next, so do not mention this message or "
        "advice you decided against giving."
    )
    return "\n".join(lines)


def review_message(kind: Decision, missing: list[Lens], *, free_transfers: int | None = None) -> str:
    """For a draft written without a brief, or without thinking."""
    lines = [
        REVIEW_MARK,
        "The manager has not seen your draft. Challenge it the way a top-10k manager would before you send it.",
    ]
    if missing:
        lines.append("Evidence you have not looked at. Get it now, in one round:")
        lines.extend(_gap_lines(kind, missing))
    lines.append("Questions the answer has to survive:")
    lines.extend(_question_lines(kind, free_transfers))
    lines.append(
        "Change the advice if it does not hold up, and keep it if it does. Then write the complete final answer, with "
        "every part the answer format asks for and the figures behind each reason. The manager never saw the draft, "
        "so do not mention it, this review, or advice you decided against giving."
    )
    return "\n".join(lines)


def gap_message(kind: Decision, missing: list[Lens]) -> str:
    """The reminder when a draft arrives without reads the brief or the review asked for."""
    return "\n".join(
        [
            REVIEW_MARK,
            "You still have not looked at the evidence below, so this is not ready to send. Read it now, in one round:",
            *_gap_lines(kind, missing),
            "Then write the complete final answer. If a read fails, say in one clause what you could not check. "
            "Do not mention this message.",
        ]
    )
