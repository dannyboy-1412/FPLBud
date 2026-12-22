"""What an advice turn has looked at, and the challenge it gets before the answer goes out.

The model decides its own reads. This module only notices when a draft is advice, works out which
kinds of evidence are still missing, and writes one review message. The model then fills the gaps or
defends the draft, and answers once more. A lookup never triggers it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from fplcore.chat.types import ToolCall, ToolResult
from fplcore.constants import MAX_FREE_TRANSFERS

Decision = Literal["transfers", "captain", "squad"]
Lens = Literal["minutes", "chances", "opponents", "news"]

REVIEW_MARK = "[REVIEW BEFORE SENDING]"

_DECISION_TOOLS: dict[str, Decision] = {
    "get_plan_suggestions": "transfers",
    "run_transfer_optimiser": "transfers",
    "evaluate_transfers": "transfers",
    "find_replacements": "transfers",
    "scout_targets": "transfers",
    "get_captain_options": "captain",
    "get_best_lineup": "squad",
    "review_my_squad": "squad",
}
_DECISION_SKILLS: dict[str, Decision] = {
    "transfers": "transfers",
    "captaincy": "captain",
    "chips": "squad",
    "squad_review": "squad",
    "rank_strategy": "squad",
}
_LENSES: dict[str, frozenset[Lens]] = {
    "scout_my_squad": frozenset({"minutes", "chances", "opponents"}),
    "scout_targets": frozenset({"minutes", "chances", "opponents"}),
    "get_captain_options": frozenset({"minutes", "chances", "opponents"}),
    "analyse_player": frozenset({"minutes", "chances", "opponents"}),
    "rank_players": frozenset({"chances"}),
    "analyse_matchup": frozenset({"opponents"}),
    "get_team_stats": frozenset({"opponents"}),
    "search_news": frozenset({"news"}),
}
_NEEDED: dict[Decision, tuple[Lens, ...]] = {
    "transfers": ("minutes", "chances", "opponents", "news"),
    "captain": ("minutes", "chances", "opponents"),
    "squad": ("minutes", "chances", "opponents"),
}
_GAPS: dict[Lens, str] = {
    "minutes": "Minutes and role: you have not checked who is nailed and who is being rotated. Use scout_my_squad.",
    "chances": "Chances: you have not checked xGI, set pieces or finishing against xG. Use scout_my_squad or scout_targets.",
    "opponents": "Opponents: you have not checked how good the next opponents really are. Use scout_my_squad or scout_targets.",
    "news": (
        "News: you have not searched for team news. Search once for the player you most want to buy or sell, "
        "or for a flagged starter."
    ),
}
_CHALLENGES: dict[Decision, tuple[str, ...]] = {
    "transfers": (
        "Take each move alone. Would you still make it if no projection existed? Name the footballing reason. Drop any move without one.",
        "Does the player going out actually start? If he sits on the bench, the move gains almost nothing.",
        "Is a better player already on the bench, goalkeepers included? Starting him costs nothing, so say it first.",
        "How many transfers do you keep, and what are they for? Spare transfers are not a reason to use them. But if a second starter is a real problem, say so and fix him too.",
        "Are you selling a good player on a short bad run, or buying one whose goals are well above his xG?",
        "Has every move you recommend been checked together, in one evaluate_transfers call?",
    ),
    "captain": (
        "Who has the highest ceiling, judged on chances, penalties and the opponent, and not on the projection?",
        "If you are going against the captain most managers will pick, is the case strong enough for the risk?",
    ),
    "squad": (
        "Is the biggest problem you name really the biggest, or only the lowest projection?",
        "Is a better player already on the bench, goalkeepers included?",
        "Have you said what to do first, and what can wait?",
    ),
}

_AT_THE_CAP = (
    "At the transfer cap a roll throws one away. If you say roll, have you scouted replacements for at least "
    "two of the weakest starters, in different positions? If not, do it now with scout_targets."
)


def decision_kind(ran: Iterable[tuple[ToolCall, ToolResult]]) -> Decision | None:
    """The kind of advice this turn is building, or None for a lookup. Transfers win a tie."""
    found: set[Decision] = set()
    for call, result in ran:
        if not result.ok:
            continue
        if call.name == "load_skill":
            kind = _DECISION_SKILLS.get(str((call.arguments or {}).get("name") or ""))
        else:
            kind = _DECISION_TOOLS.get(call.name)
        if kind is not None:
            found.add(kind)
    for kind in ("transfers", "captain", "squad"):
        if kind in found:
            return kind
    return None


def missing_lenses(
    kind: Decision,
    ran: Iterable[tuple[ToolCall, ToolResult]],
    *,
    news_available: bool,
) -> list[Lens]:
    seen: set[Lens] = set()
    for call, result in ran:
        # A search that failed was still tried. Asking again would only spend the turn.
        if result.ok or call.name == "search_news":
            seen |= _LENSES.get(call.name, frozenset())
    return [lens for lens in _NEEDED[kind] if lens not in seen and (lens != "news" or news_available)]


def review_message(kind: Decision, missing: list[Lens], *, free_transfers: int | None = None) -> str:
    lines = [
        REVIEW_MARK,
        "The manager has not seen your draft. Challenge it the way a top-10k manager would before you send it.",
    ]
    if missing:
        lines.append("Evidence you have not looked at. Get it now, in one round:")
        lines.extend(f"- {_GAPS[lens]}" for lens in missing)
    lines.append("Questions the answer has to survive:")
    lines.extend(f"- {question}" for question in _CHALLENGES[kind])
    if kind == "transfers" and free_transfers is not None and free_transfers >= MAX_FREE_TRANSFERS:
        lines.append(f"- {_AT_THE_CAP}")
    lines.append("- Does every figure you quote match what you read? \"At least 80 minutes\" must be true of every match.")
    lines.append(
        "Change the advice if it does not hold up, and keep it if it does. Then write the complete final answer, with "
        "every part the answer format asks for and the figures behind each reason. The manager never saw the draft, "
        "so do not mention it, this review, or advice you decided against giving."
    )
    return "\n".join(lines)
