"""Advice is built on scouting evidence, judged as one package, and challenged once before it is sent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from fplcore.chat.events import MessageDelta
from fplcore.chat.evidence import REVIEW_MARK, decision_kind, missing_lenses, review_message
from fplcore.chat.loop import LoopFinished, run_turn
from fplcore.chat.moves import (
    MoveInput,
    ProjectedPlayer,
    order_moves,
    quote_transfers,
    xi_gains,
    xi_points,
)
from fplcore.chat.prompt import SYSTEM_PROMPT, ContextView, SquadRow, render_context
from fplcore.chat.registry import BoundTool, ToolRegistry, null_connection
from fplcore.chat.skills import all_skills
from fplcore.chat.testing import ScriptedLlm, text_turn, tool_turn
from fplcore.chat.types import ChatCfg, Message, ToolCall, ToolContext, ToolResult, failure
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


async def _turn(llm: Any, *names: str, **cfg: Any) -> tuple[LoopFinished, str]:
    shown, last = "", None
    async for event in run_turn(
        [Message(role="user", content="Suggest transfers")],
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


async def test_projection_only_advice_is_held_back_and_told_what_it_skipped() -> None:
    llm = ScriptedLlm(
        [
            tool_turn(("a", "get_plan_suggestions", {}), ("b", "evaluate_transfers", {})),
            text_turn("Use all five."),
            tool_turn(("c", "scout_my_squad", {}), ("d", "search_news", {})),
            text_turn("Make one move."),
        ]
    )
    done, shown = await _turn(llm, "get_plan_suggestions", "evaluate_transfers", "scout_my_squad", "search_news")
    assert done.text == "Make one move."
    assert "Use all five" not in shown
    review = llm.seen[2][-1].content
    assert review.startswith(REVIEW_MARK)
    assert "News:" in review and "Minutes and role:" in review
    assert "Use all five." in [message.content for message in llm.seen[2]]


async def test_a_lookup_is_never_reviewed() -> None:
    llm = ScriptedLlm([tool_turn(("a", "get_player", {})), text_turn("He costs what he costs.")])
    done, shown = await _turn(llm, "get_player")
    assert done.rounds == 2 and shown == done.text


async def test_the_draft_is_sent_when_the_review_call_fails() -> None:
    llm = ScriptedLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Sell him.")])
    done, _ = await _turn(llm, "evaluate_transfers")
    assert done.text == "Sell him."


async def test_the_draft_is_sent_when_the_review_returns_nothing() -> None:
    llm = ScriptedLlm([tool_turn(("a", "evaluate_transfers", {})), text_turn("Sell him."), text_turn(""), text_turn("")])
    done, _ = await _turn(llm, "evaluate_transfers")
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
    assert missing_lenses("transfers", ran("scout_my_squad"), news_available=True) == ["news"]
    assert missing_lenses("transfers", ran("scout_my_squad"), news_available=False) == []
    assert missing_lenses("captain", ran("get_captain_options"), news_available=True) == []
    assert "Evidence you have not" not in review_message("captain", [])
    assert "throws one away" in review_message("transfers", [], free_transfers=5)
    assert "throws one away" not in review_message("transfers", [], free_transfers=4)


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


def _squad() -> list[ProjectedPlayer]:
    shape = [(1, 2), (2, 5), (3, 5), (4, 3)]
    players, player_id = [], 1
    for position, count in shape:
        for index in range(count):
            players.append(ProjectedPlayer(player_id, position, (6.0 - index,)))
            player_id += 1
    return players


def test_a_bench_upgrade_gains_nothing_for_the_eleven() -> None:
    squad = _squad()
    spare_keeper = next(player for player in squad if player.position_id == 1 and player.proj == (5.0,))
    total, each = xi_gains(squad, [(spare_keeper.player_id, ProjectedPlayer(99, 1, (5.9,)))], 1)
    assert total == 0 and each == [0]
    starter = next(player for player in squad if player.position_id == 4)
    total, each = xi_gains(
        squad,
        [(spare_keeper.player_id, ProjectedPlayer(99, 1, (5.9,))), (starter.player_id, ProjectedPlayer(98, 4, (8.0,)))],
        1,
    )
    assert total == 2 and each == [0, 2]


def test_the_eleven_is_always_a_legal_formation() -> None:
    strong_defence = [
        ProjectedPlayer(player.player_id, player.position_id, (20.0 if player.position_id <= 2 else 1.0,))
        for player in _squad()
    ]
    # One keeper, five defenders, then the five best of the rest.
    assert xi_points(strong_defence, 1) == 20 + 5 * 20 + 5 * 1


def test_a_sale_later_in_the_list_can_pay_for_an_earlier_buy() -> None:
    squad = [SquadSlot(1, 3, 1, 60), SquadSlot(2, 4, 2, 90)]
    moves = [
        MoveInput(1, IncomingPlayer(3, 3, 3, 80, True), "A", "C", 1, 2),
        MoveInput(2, IncomingPlayer(4, 4, 4, 65, True), "B", "D", 1, 2),
    ]
    ordered = order_moves(squad, moves, bank=0)
    assert all(move.legal for move in quote_transfers(squad, ordered, bank=0, free_transfers=2, horizon=1).moves)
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
    view = ContextView(decision_gw=17, has_team=True, starters=[SquadRow(7, "Isak", "LIV", "FWD", 9.2, 4.2, "a")])
    text = render_context(view)
    assert "7 Isak LIV £9.2m a" in text
    assert "proj 4.2" not in text
    assert "new set of all four chips opens in GW 20" in text
    assert "new set" not in render_context(ContextView(decision_gw=20, has_team=True))


def test_no_instruction_makes_the_projection_the_decision() -> None:
    text = SYSTEM_PROMPT + "".join(skill.body for skill in all_skills().values())
    for phrase in ("highest expected points", "move that\n  projects higher", "Start from the projections", "Default to expected points"):
        assert phrase not in text
