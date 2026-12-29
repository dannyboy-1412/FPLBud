"""Advice is built on scouting evidence, judged as one package, and challenged before it is written."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from fplcore.chat.events import MessageDelta
from fplcore.chat.evidence import (
    BRIEF_MARK,
    REVIEW_MARK,
    asks_for_advice,
    brief_message,
    decision_kind,
    gap_message,
    missing_lenses,
    review_message,
)
from fplcore.chat.loop import LoopFinished, run_turn
from fplcore.chat.moves import MoveInput, order_moves, quote_transfers, read_moves
from fplcore.chat.prompt import ContextView, SquadRow, render_context
from fplcore.chat.registry import BoundTool, ToolRegistry, null_connection
from fplcore.chat.testing import ScriptedLlm, text_turn, tool_turn
from fplcore.chat.types import ChatCfg, Message, ToolCall, ToolContext, ToolResult, failure
from fplcore.projections import SquadOption
from fplcore.rules import IncomingPlayer, SquadSlot
from fplcore.stats.scouting import (
    ClubStrength,
    evidence_card,
    fixture_lines,
    fixture_read,
    minutes_line,
    shortlist,
)


class _Any(BaseModel):
    model_config = ConfigDict(extra="allow")


def _tool(name: str) -> BoundTool:
    return BoundTool(name, name, _Any, lambda ctx, args, conn: ToolResult(ok=True, data={"name": "Isak", "id": 7}))


def _ctx() -> ToolContext:
    return ToolContext(
        user_id="u", entry_id=1, season_id="2026/27", weights={}, snapshot_id=1, data_version=1,
        now=datetime(2026, 12, 22, tzinfo=UTC), has_team=True,
    )


async def _turn(
    llm: Any, *names: str, question: str = "Suggest transfers", **cfg: Any
) -> tuple[LoopFinished, str]:
    shown, last = "", None
    async for event in run_turn(
        [Message(role="user", content=question)],
        llm=llm,
        tools=ToolRegistry([_tool(name) for name in names], open_conn=null_connection),
        cfg=ChatCfg(**{"max_rounds": 8, **cfg}),
        ctx=_ctx(),
        context=ContextView(decision_gw=17, names={7: "Isak"}),
    ):
        if isinstance(event, MessageDelta):
            shown += event.text
        last = event
    assert isinstance(last, LoopFinished), last
    return last, shown


async def test_advice_without_research_is_held_back_and_told_what_it_skipped() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("a", "get_best_lineup", {})),
            text_turn("Use all five."),
            tool_turn(("c", "scout_my_squad", {}), ("d", "search_news", {})),
            text_turn("Make one move."),
        ]
    )
    done, shown = await _turn(llm, "get_best_lineup", "scout_my_squad", "search_news")
    assert done.text == "Make one move."
    assert "Use all five" not in shown
    review = llm.seen[2][-1].content
    assert review.startswith(REVIEW_MARK)
    assert "News:" in review and "Minutes and role:" in review
    assert "Use all five." in [message.content for message in llm.seen[2]]


async def test_researched_advice_is_written_once_and_shown_as_it_is_written() -> None:
    llm = ScriptedLlm(
        [tool_turn(("a", "evaluate_transfers", {}), ("b", "search_news", {})), text_turn("Sell him.")]
    )
    done, shown = await _turn(llm, "evaluate_transfers", "search_news")
    assert done.text == shown == "Sell him."
    assert len(llm.seen) == 2
    brief = llm.seen[1][-1].content
    assert brief.startswith(BRIEF_MARK) and "best argument against" in brief
    assert "Evidence you have not" not in brief


async def test_the_brief_says_what_is_missing_before_anything_is_written() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("a", "evaluate_transfers", {})),
            tool_turn(("b", "search_news", {})),
            text_turn("Sell him."),
        ]
    )
    done, shown = await _turn(llm, "evaluate_transfers", "search_news")
    assert done.text == shown == "Sell him."
    assert "News:" in llm.seen[1][-1].content
    # One brief for each kind of decision, however many rounds follow.
    assert sum(message.content.startswith(BRIEF_MARK) for message in llm.seen[2]) == 1


async def test_a_question_that_turns_into_a_bigger_one_is_briefed_again() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("a", "scout_my_squad", {}), ("b", "search_news", {}), ("c", "review_my_squad", {})),
            tool_turn(("d", "evaluate_transfers", {})),
            text_turn("Sell him."),
        ]
    )
    await _turn(llm, "scout_my_squad", "search_news", "review_my_squad", "evaluate_transfers", question="Rate my team")
    briefs = [message.content for message in llm.seen[2] if message.content.startswith(BRIEF_MARK)]
    assert len(briefs) == 2 and "one evaluate_transfers call" in briefs[1]


async def test_advice_given_without_any_lookup_still_gets_the_full_review() -> None:
    llm = ScriptedLlm(
        [text_turn("Captain him."), tool_turn(("a", "get_captain_options", {}), ("b", "search_news", {})), text_turn("Captain Isak.")]
    )
    done, shown = await _turn(llm, "get_captain_options", "search_news", question="Who should I captain?")
    assert done.text == shown == "Captain Isak."
    review = llm.seen[1][-1].content
    assert review.startswith(REVIEW_MARK) and "best argument against" in review


async def test_a_draft_written_without_thinking_is_reviewed_and_never_shown() -> None:
    thought = text_turn("Sell him.")
    thought.usage.reasoning_tokens = 40
    lookups = tool_turn(("a", "evaluate_transfers", {}), ("b", "search_news", {}))
    llm = ScriptedLlm([lookups, text_turn("Sell him? Wait, correction."), thought])
    done, shown = await _turn(llm, "evaluate_transfers", "search_news", reasoning_effort="medium")
    assert done.text == shown == "Sell him."
    assert llm.seen[2][-1].content.startswith(REVIEW_MARK)


async def test_a_buy_verdict_is_researched_like_any_other_decision() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("a", "get_player", {})),
            text_turn("Yes, buy him."),
            tool_turn(("b", "analyse_player", {}), ("c", "search_news", {})),
            text_turn("No, wait a week."),
        ]
    )
    done, shown = await _turn(
        llm, "get_player", "analyse_player", "search_news", question="Should I buy Isak?"
    )
    assert done.text == shown == "No, wait a week."
    assert "best argument against" in llm.seen[1][-1].content
    assert "Chances:" in llm.seen[2][-1].content


async def test_skipping_the_missing_evidence_twice_gets_one_last_reminder() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("a", "evaluate_transfers", {})),
            text_turn("Sell him."),
            text_turn("Still sell him."),
            tool_turn(("b", "search_news", {})),
            text_turn("Sell him, he is out for a month."),
        ]
    )
    done, _ = await _turn(llm, "evaluate_transfers", "search_news")
    assert done.text == "Sell him, he is out for a month."
    assert "still have not looked" in llm.seen[3][-1].content


async def test_a_lookup_is_never_reviewed() -> None:
    llm = ScriptedLlm([tool_turn(("a", "get_player", {})), text_turn("He costs what he costs.")])
    done, shown = await _turn(llm, "get_player", question="How much does Isak cost?")
    assert done.rounds == 2 and shown == done.text


async def test_the_draft_is_sent_when_the_review_call_fails() -> None:
    llm = ScriptedLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Sell him.")])
    done, _ = await _turn(llm, "evaluate_transfers", "search_news")
    assert done.text == "Sell him."


async def test_the_draft_is_sent_when_the_review_returns_nothing() -> None:
    llm = ScriptedLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Sell him."), text_turn(""), text_turn("")])
    done, _ = await _turn(llm, "evaluate_transfers", "search_news")
    assert done.text == "Sell him."


@pytest.mark.parametrize("cfg", [{"review_advice": False}, {"max_rounds": 2}, {"review_min_seconds": 500.0}])
async def test_no_review_when_it_is_off_or_there_is_no_room(cfg: dict[str, Any]) -> None:
    llm = ScriptedLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Sell him.")])
    done, shown = await _turn(llm, "evaluate_transfers", **cfg)
    assert done.text == shown == "Sell him."
    assert len(llm.seen) == 2


def test_evidence_gaps_follow_the_kind_of_decision() -> None:
    def ran(*names: str, ok: bool = True) -> list[tuple[ToolCall, ToolResult]]:
        return [(ToolCall("x", name, {}), ToolResult(ok=True) if ok else failure("X", "x")) for name in names]

    assert decision_kind(ran("get_team_results")) is None
    assert decision_kind(ran("evaluate_transfers", ok=False)) is None
    assert decision_kind([(ToolCall("x", "load_skill", {"name": "captaincy"}), ToolResult(ok=True))]) == "captain"
    assert missing_lenses("transfers", ran("scout_my_squad")) == ["news"]
    assert missing_lenses("transfers", ran("scout_my_squad"), has_tool=lambda name: name != "search_news") == []
    assert missing_lenses("captain", ran("get_captain_options")) == ["news"]
    assert missing_lenses("captain", ran("get_captain_options", "search_news")) == []
    assert missing_lenses("chips", ran("scout_my_squad", "search_news")) == ["calendar"]
    assert "ticker" in gap_message("chips", ["calendar"])
    for message in (brief_message, review_message):
        assert "Evidence you have not" not in message("captain", [])
        assert "throws one away" in message("transfers", [], free_transfers=5)
        assert "throws one away" not in message("transfers", [], free_transfers=4)


@pytest.mark.parametrize(
    "question",
    [
        "Should I buy Isak?", "Is Isak worth it?", "Isak or Haaland?", "Do you rate Isak?", "Thoughts on Isak?",
        "Who should I captain?", "Best midfielder under 7?", "Bench Isak?",
    ],
)
def test_questions_that_want_a_judgement(question: str) -> None:
    assert asks_for_advice(question)


@pytest.mark.parametrize(
    "question",
    [
        "How many points does Isak have?", "When is the deadline?", "What is Isak's price?",
        "How does the wildcard work?", "Who has the most goals?", "Is Isak injured?", "Show my team",
    ],
)
def test_questions_that_want_a_fact(question: str) -> None:
    assert not asks_for_advice(question)
    report = [(ToolCall("x", "analyse_player", {}), ToolResult(ok=True))]
    assert decision_kind(report, question, names_player=True) is None


async def test_a_follow_up_can_quote_what_an_earlier_question_looked_up() -> None:
    from fplcore.chat.guard import GroundingFinaliser

    card = ToolResult(ok=True, data={"players": [{"id": 366, "name": "Wirtz", "price_m": 8.1}]})
    history = [
        Message(role="user", content="Suggest transfers"),
        Message(role="tool", content=card.to_model_text(), tool_call_id="a"),
        Message(role="tool", content="[earlier result cleared to save space]", tool_call_id="b"),
        Message(role="assistant", content="Buy him for £9.9m."),
        Message(role="user", content="Why him?"),
    ]

    async def ask(answer: str) -> LoopFinished:
        last = None
        async for event in run_turn(
            list(history),
            llm=ScriptedLlm([text_turn(answer), text_turn(answer)]),
            tools=ToolRegistry([], open_conn=null_connection),
            cfg=ChatCfg(),
            ctx=_ctx(),
            context=ContextView(decision_gw=17, has_team=True, bank_m=1.8),
            finaliser=GroundingFinaliser(),
        ):
            last = event
        assert isinstance(last, LoopFinished)
        return last

    good = await ask("[[p:366|Wirtz]] costs £8.1m and you have £1.8m in the bank.")
    assert good.grounding == "ok", good.flags
    # What an earlier answer said is not a source. Only what was looked up is.
    assert (await ask("[[p:366|Wirtz]] costs £9.9m.")).grounding == "fallback"


# ---------- the package and the starting eleven ----------


def _option(player_id: int, position: int, *rating: float) -> SquadOption:
    return SquadOption(
        id=player_id, web_name=f"P{player_id}", team_id=player_id, position_id=position, cost=50, sell=50,
        in_squad=player_id <= 15, can_in=True, locked=False, proj=rating, scores_gw1={},
    )


def _squad() -> list[SquadOption]:
    """Two goalkeepers, five defenders, five midfielders and three forwards, the best first in each position."""
    positions = [1] * 2 + [2] * 5 + [3] * 5 + [4] * 3
    return [_option(at + 1, position, 6.0 - positions[:at].count(position)) for at, position in enumerate(positions)]


def test_a_better_bench_player_is_not_an_upgrade() -> None:
    squad = _squad()
    keeper, forward = squad[1], squad[12]
    alone = read_moves(squad, [(keeper, _option(99, 1, 5.9))], weeks=1, hits=0)
    assert alone.roles[0].read == "bench_only" and alone.roles[0].out_starts == alone.roles[0].in_starts == 0
    both = read_moves(
        squad, [(keeper, _option(99, 1, 5.9)), (forward, _option(98, 4, 8.0))], weeks=1, hits=1
    )
    assert [role.read for role in both.roles] == ["bench_only", "clear_upgrade"]
    assert both.roles[1].in_starts == 1


def test_a_hit_has_to_be_covered_by_the_eleven() -> None:
    squad = _squad()
    forward = squad[12]
    small = read_moves(squad, [(forward, _option(98, 4, 6.4))], weeks=1, hits=1)
    assert small.roles[0].read == "slight" and small.hit == "not_justified"
    out_injured = [*squad[:12], _option(13, 4, 0.0), *squad[13:]]
    covered = read_moves(out_injured, [(out_injured[12], _option(98, 4, 9.0))], weeks=1, hits=1)
    assert covered.hit == "justified"
    assert read_moves(squad, [(forward, _option(98, 4, 3.0))], weeks=1, hits=0).roles[0].read in {"downgrade", "bench_only"}


def test_a_sale_later_in_the_list_can_pay_for_an_earlier_buy() -> None:
    squad = [SquadSlot(1, 3, 1, 60), SquadSlot(2, 4, 2, 90)]
    moves = [
        MoveInput(1, IncomingPlayer(3, 3, 3, 80, True), "A", "C"),
        MoveInput(2, IncomingPlayer(4, 4, 4, 65, True), "B", "D"),
    ]
    ordered = order_moves(squad, moves, bank=0)
    assert all(move.legal for move in quote_transfers(squad, ordered, bank=0, free_transfers=2).moves)
    assert order_moves(squad, moves[:1], bank=0) == moves[:1]


# ---------- evidence cards ----------


def _player(player_id: int = 1, position: int = 4, **extra: Any) -> dict[str, Any]:
    return {
        "id": player_id, "web_name": f"P{player_id}", "team_short": "AAA", "team_id": 1, "position_id": position,
        "now_cost": 90, "selected_by_percent": 20, "minutes": 1200, "starts": 14, "total_points": 70,
        "points_per_game": 5, "form": 4, "goals_scored": 5, "assists": 1, "expected_goals": 8.2,
        "expected_assists": 1.0, "status": "a", "chance_of_playing_next_round": None, "penalties_order": 1, **extra,
    }


def _match(gw: int, minutes: int = 90, points: int = 2) -> dict[str, Any]:
    return {
        "round": gw, "minutes": minutes, "starts": int(minutes >= 60), "total_points": points,
        "expected_goals": 0.6, "expected_assists": 0.1, "defensive_contribution": 12,
    }


def test_a_good_player_in_a_bad_run_reads_as_unlucky_not_poor() -> None:
    rows = [_match(gw) for gw in (15, 14, 13, 12)]
    card = evidence_card(_player(), rows, minutes=[90, 90, 90, 90], fixtures=[], club=None)
    assert {"nailed", "scoring_below_xg", "on_penalties", "four_blanks_running"} <= set(card["signals"])
    assert card["set_pieces"] == ["penalties"]
    assert "proj" not in str(card)


def test_missed_matches_count_as_zero_and_club_blanks_do_not() -> None:
    assert minutes_line([_match(15), _match(13, 30)], [15, 14, 13, 12], {15, 14, 13}) == [90, 0, 30]
    card = evidence_card(_player(), [_match(15, 10)], minutes=[10, 0, 0, 90], fixtures=[], club=None)
    assert "losing_minutes" in card["signals"]
    once = evidence_card(_player(), [_match(15)], minutes=[71, 75, 28, 90, 90, 90], fixtures=[], club=None)
    assert not {"rotation_risk", "losing_minutes"} & set(once["signals"])


def test_opponents_are_rated_for_the_position() -> None:
    leaky_but_sharp = ClubStrength(xg_pg=2.1, xga_pg=2.0, clean_sheet_pct=10, attack_rank=2, defence_rank=19)
    assert fixture_read(4, leaky_but_sharp) == "good"
    assert fixture_read(2, leaky_but_sharp) == "hard"
    assert fixture_read(4, None) == "unknown"
    row = {"event": 17, "team_h": 2, "team_a": 1, "home_short": "BBB", "away_short": "AAA"}
    lines = fixture_lines(4, 1, [row], [17, 18], {2: leaky_but_sharp})
    assert lines[0]["matches"] == [{"opp": "BBB", "home": False, "read": "good", "opp_xga_pg": 2.0}]
    assert lines[1] == {"gw": 18, "matches": []}


def test_shortlist_ranks_on_several_measures_and_names_them() -> None:
    pool = [
        _player(1, points_per_game=7, form=8),
        _player(2, points_per_game=3, form=2, expected_goals=2.0),
        _player(3, minutes=90, points_per_game=9),
    ]
    totals = {1: {"minutes": 540, "expected_goals": 5}, 2: {"minutes": 200, "expected_goals": 0.2}}
    found = shortlist(pool, totals, {}, {}, limit=5)
    assert [item.player["id"] for item in found] == [1, 2]
    assert "points_per_game" in found[0].leads_on


# ---------- what the model is told ----------


def test_the_pinned_squad_carries_no_projection_and_names_the_chip_reset() -> None:
    view = ContextView(decision_gw=17, has_team=True, starters=[SquadRow(7, "Isak", "LIV", "FWD", 9.2, "a")])
    text = render_context(view)
    assert "7 Isak LIV £9.2m a" in text
    assert "proj" not in text
    assert "new set of all four chips opens in GW 20" in text
    assert "new set" not in render_context(ContextView(decision_gw=20, has_team=True))
