"""Captain candidates for the next gameweek, with the evidence on each one."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from api.chat.tools.common import NoArgs, ok
from api.chat.tools.judging import PROSE_KEYS, judge
from api.chat.tools.lineup import lineup_payload
from api.chat.tools.reading import lookup_as_of, no_team, user_snapshot
from api.chat.tools.scout import CARD_NOTE, cards_for, load_board
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import latest_crowd_captain
from fplcore.stats.analysis import season_profile

MIDFIELDER, FORWARD = 3, 4


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del args
    snapshot = user_snapshot(ctx, conn)
    if snapshot is None:
        return no_team()
    crowd = _crowd(latest_crowd_captain(conn))
    lineup = lineup_payload(ctx, conn)
    return ok(
        {
            "candidates": _candidates(ctx, conn, crowd),
            "most_captained": crowd,
            "suggested": _suggested(lineup) if isinstance(lineup, dict) else None,
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            CARD_NOTE,
            "candidates are the squad's midfielders and forwards with the best chances and records. Defenders and "
            "goalkeepers are left out because they almost never have the ceiling. ceiling grades the chance of a big "
            "score from 1 to 5.",
            "Decide on chances, penalties, minutes and the opponent. most_captained is last gameweek's crowd pick. "
            "suggested is FPLBud's own pick, which the manager has not seen. If you differ, say why.",
        ],
    )


def _candidates(ctx: ToolContext, conn: Any, crowd: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Cards for the squad's best attackers, plus the crowd's captain when he is someone else."""
    snapshot = user_snapshot(ctx, conn)
    squad = {int(pick["element"]) for pick in snapshot.picks} if snapshot is not None else set()
    board = load_board(conn, ctx.season_id or current_season_id(conn))
    attackers = [
        board.players[player_id]
        for player_id in squad
        if player_id in board.players and int(board.players[player_id]["position_id"]) in {MIDFIELDER, FORWARD}
    ]
    by_points = sorted(attackers, key=lambda row: float(row["points_per_game"] or 0), reverse=True)[:4]
    by_chances = sorted(attackers, key=lambda row: season_profile(row)["xgi_per90"] or 0.0, reverse=True)[:4]
    chosen = list(dict.fromkeys(int(row["id"]) for row in [*by_points, *by_chances]))
    if crowd is not None and crowd["id"] not in chosen:
        chosen.append(crowd["id"])
    judged = judge(ctx, conn, snapshot, weeks=1)
    cards = []
    for player_id, card in cards_for(conn, board, chosen).items():
        known = judged is not None and player_id in judged.options
        case = judged.case(player_id) if judged is not None and known else None
        cards.append(
            {
                **card,
                "in_squad": player_id in squad,
                "tier": case.tier(0) if case else None,
                "ceiling": case.ceiling_grade if case else None,
            }
        )
    return sorted(cards, key=lambda card: (not card["in_squad"], -(card["ceiling"] or 0), -(card.get("xgi90") or 0.0)))


def _crowd(crowd: dict[str, Any] | None) -> dict[str, Any] | None:
    if crowd is None:
        return None
    return {"id": int(crowd["most_captained"]), "name": crowd["web_name"], "team": crowd["team_short"]}


def _suggested(lineup: dict[str, Any]) -> dict[str, Any] | None:
    pick = next((option for option in lineup["captain"] if option["id"] == lineup["captain_id"]), None)
    if pick is None:
        return None
    return {"id": pick["id"], "name": pick["name"], "note": pick["note"], "close": lineup["captain_close"]}


get_captain_options = BoundTool(
    name="get_captain_options",
    description=(
        "Captain candidates from this squad with scouting evidence: chances, penalties, points per game, minutes, "
        "the opponent's real defence and how high each one's ceiling is, plus the most captained player and the "
        "captain FPLBud suggests. Use for captain, vice and Triple Captain questions."
    ),
    args_model=NoArgs,
    handler=_run,
    timeout_s=15.0,
    long_text_keys=PROSE_KEYS,
    result_token_cap=5000,
)
