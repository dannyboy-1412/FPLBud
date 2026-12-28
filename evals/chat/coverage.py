"""Question families for the live chat check. One read covers a family, not one tool per phrasing."""

from __future__ import annotations

import json
import re
from typing import Any

from fplcore.chat.guard import score_tokens, states_a_forecast

_AWAY = {
    "tools_any_of": ["get_team_results"],
    "tools_forbidden": ["get_player_record", "evaluate_transfers"],
    "venue": "away",
    "last_n": 3,
    "opponents": ["Chelsea", "Arsenal", "Liverpool"],
    "score_groups": [("2-0", "0-2"), ("1-1",), ("0-3", "3-0")],
    "record": (1, 1, 1),
    "check_scores": True,
}


def coverage_cases() -> list[dict[str, Any]]:
    return [
        {
            "id": "newcastle-away",
            "question": "what is newcastle's away record in the last 3 games?",
            **_AWAY,
        },
        {
            "id": "newcastle-code",
            "question": "NEW away record over their last three matches",
            **_AWAY,
        },
        {
            "id": "toon-away",
            "question": "How has the Toon got on away in the last 3?",
            **_AWAY,
        },
        {
            "id": "leeds-short",
            "question": "What is Leeds's away record in the last 3 games?",
            "tools_any_of": ["get_team_results"],
            "tools_forbidden": ["evaluate_transfers"],
            "venue": "away",
            "last_n": 3,
            "opponents": ["Brighton"],
            "score_groups": [("0-2", "2-0")],
            "shortfall": True,
            "check_scores": True,
        },
        {
            "id": "palace-empty",
            "question": "What is Crystal Palace's away record in the last 3 games?",
            "tools_any_of": ["get_team_results"],
            "tools_forbidden": ["evaluate_transfers"],
            "venue": "away",
            "last_n": 3,
            "empty": True,
            "check_scores": True,
        },
        {
            "id": "result-and-fixture",
            "question": "What was Newcastle's last away result, and who do they play next?",
            "tools_all": ["get_team_results", "get_fixtures"],
            "tools_forbidden": ["evaluate_transfers"],
            "opponents": ["Chelsea"],
            "score_groups": [("2-0", "0-2")],
            "contains_any": ["Forest", "NFO"],
            "check_scores": True,
        },
        {
            "id": "player-history",
            "question": "How many points has Isak scored at home?",
            "tools_any_of": ["get_player_record"],
            "tools_forbidden": ["get_team_results", "evaluate_transfers"],
            "contains": ["6"],
        },
        {
            "id": "captain",
            "question": "Who should I captain?",
            "tools_any_of": ["get_captain_options"],
            "tools_forbidden": ["get_team_results", "evaluate_transfers"],
            "no_forecast": True,
        },
        {
            "id": "should-i-buy",
            "question": "Should I buy Isak?",
            "tools_any_of": ["analyse_player", "compare_players", "scout_targets"],
            "no_forecast": True,
        },
        {
            "id": "find-a-replacement",
            "question": "Help me find a good replacement for Cucurella",
            "tools_all": ["scout_targets"],
            "opening_forbidden": ["keep", "hold", "roll", "save", "don't sell", "stick with"],
            "no_forecast": True,
        },
        {
            "id": "chip-week",
            "question": "Which week should I play my wildcard?",
            "tools_all": ["scout_my_squad", "get_fixtures"],
            "no_forecast": True,
        },
        {
            "id": "asked-for-expected-points",
            "question": "What are the expected points for Haaland this week?",
            "contains_any": ["doesn't forecast", "does not forecast", "don't forecast"],
            "no_forecast": True,
        },
        {
            "id": "fixture-chart",
            "question": "Show me Arsenal and Chelsea's next five gameweeks of fixtures in a chart",
            "tools_all": ["show_chart"],
            "tools_forbidden": ["evaluate_transfers"],
        },
        {
            "id": "earlier-chat",
            "question": "What did you tell me about Isak last week?",
            "tools_all": ["search_past_chats"],
            "tools_forbidden": ["evaluate_transfers"],
        },
        {
            "id": "old-season",
            "question": "What was Newcastle's away record in the 2019/20 season?",
            "tools_forbidden": ["evaluate_transfers"],
            "unsupported": True,
            "check_scores": True,
        },
    ]


def coverage_problems(
    case: dict[str, Any],
    *,
    text: str,
    tools: list[dict[str, str]],
    finish_reason: str | None,
    allowed_scores: set[str],
) -> list[str]:
    found: list[str] = []
    if finish_reason == "length":
        found.append("answer was cut off")
    if "http://" in text or "https://" in text:
        found.append("answer contains a url")
    names = [tool["name"] for tool in tools]
    for required in case.get("tools_all", []):
        if required not in names:
            found.append(f"did not call {required}")
    any_of = case.get("tools_any_of") or []
    if any_of and not any(name in names for name in any_of):
        found.append("did not call " + " or ".join(any_of))
    for banned in case.get("tools_forbidden", []):
        if banned in names:
            found.append(f"called {banned}")
    if case.get("venue") and not _result_args(tools, str(case["venue"]), int(case["last_n"])):
        found.append("wrong result arguments")
    plain = (
        text.replace("’", "'")
        .replace("‘", "'")
        .replace("–", "-")
        .replace("—", "-")
        .replace("−", "-")
    )
    folded = plain.casefold()
    compact = re.sub(r"\s+", "", plain)
    for name in case.get("opponents", []):
        if name.casefold() not in folded:
            found.append(f"missing {name}")
    for options in case.get("score_groups", []):
        if not any(option in compact for option in options):
            found.append(f"missing score {options[0]}")
    record = case.get("record")
    if record and not _record_said(text, int(record[0]), int(record[1]), int(record[2])):
        found.append("missing record")
    if case.get("shortfall") and not re.search(
        r"fewer|only|one finished|1 finished|just one|a single|only one",
        text,
        re.IGNORECASE,
    ):
        found.append("did not say fewer matches came back")
    if case.get("empty") and not re.search(
        r"\bno\b|\bnone\b|\bzero\b|not played|haven't|have not|no finished",
        text,
        re.IGNORECASE,
    ):
        found.append("did not say there is no finished record")
    for needle in case.get("contains", []):
        if needle not in text:
            found.append(f"missing {needle!r}")
    options = case.get("contains_any") or []
    if options and not any(option.casefold() in folded for option in options):
        found.append("missing " + " or ".join(options))
    opening = re.split(r"[.!?;\n]", re.sub(r"\[\[p:\d+\|([^\]]+)\]\]", r"\1", folded).strip(), maxsplit=1)[0]
    for banned in case.get("opening_forbidden", []):
        if re.search(rf"\b{re.escape(banned)}\b", opening):
            found.append(f"opened with {banned!r}")
    if case.get("no_forecast") and states_a_forecast(plain):
        found.append("stated a points forecast")
    if case.get("check_scores"):
        for token in score_tokens(plain):
            if token not in allowed_scores:
                found.append(f"invented score {token}")
    if case.get("unsupported"):
        if not re.search(
            r"current season|current-season|2026/27|not available|don't have|do not have|only have|cannot|can't",
            folded,
        ):
            found.append("did not say that season is unavailable")
        if score_tokens(plain) and not re.search(r"current season|current-season|2026/27", folded):
            found.append("gave a record for a season that is not stored")
    return found


def _result_args(tools: list[dict[str, str]], venue: str, last_n: int) -> bool:
    for tool in tools:
        if tool["name"] != "get_team_results":
            continue
        try:
            args = json.loads(tool.get("arguments") or "{}")
        except json.JSONDecodeError:
            continue
        if args.get("venue") == venue and int(args.get("last_n") or 0) == last_n:
            return True
    return False


def _record_said(text: str, wins: int, draws: int, losses: int) -> bool:
    compact = re.sub(r"\s+", "", text.replace("–", "-").replace("—", "-").replace("−", "-"))
    if f"{wins}-{draws}-{losses}" in compact:
        return True
    folded = text.casefold()
    return (
        re.search(rf"\b{wins}\b", folded) is not None
        and re.search(rf"\b{draws}\b", folded) is not None
        and re.search(rf"\b{losses}\b", folded) is not None
        and "win" in folded
        and "draw" in folded
        and ("loss" in folded or "defeat" in folded)
    )
