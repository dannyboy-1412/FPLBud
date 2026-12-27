"""Check a set of transfers: legality, budget and hits, who would start, and the evidence side by side."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.context import pounds
from api.chat.tools.common import ok
from api.chat.tools.judging import GRADE_NOTE, PROSE_KEYS, Judged, judge, side_by_side, tiers
from api.chat.tools.reading import lookup_as_of, no_team, user_snapshot
from fplcore.chat.moves import (
    HitReading,
    MoveInput,
    MoveRole,
    order_moves,
    quote_transfers,
    read_moves,
)
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.projections import SquadOption
from fplcore.rules import IncomingPlayer, SquadSlot

HIT_READS: dict[HitReading, str] = {
    "none": "No hit. These are covered by free transfers.",
    "justified": "The moves improve the eleven by enough over this window to cover the hit.",
    "hard_to_justify": "The hit is a coin toss over this window. Only take it if a starter will not play.",
    "not_justified": "The moves do not improve the eleven by enough to cover the hit. Make fewer moves.",
}
READ_NOTE = (
    "read says what each move does to the starting eleven with the others already made: clear_upgrade, slight, level, "
    "downgrade, or bench_only when the new player would not start. evidence compares the two for the next gameweek."
)


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")
    out_player_id: int
    in_player_id: int


class EvaluateTransfersArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    moves: list[Move] = Field(min_length=1, max_length=5)
    horizon: Literal[1, 3, 5]


def _evaluate(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = EvaluateTransfersArgs.model_validate(args.model_dump())
    snapshot = user_snapshot(ctx, conn)
    if snapshot is None:
        return no_team()
    judged = judge(ctx, conn, snapshot, weeks=parsed.horizon)
    if judged is None:
        return failure("NO_DATA", "No player data is loaded.")
    options = judged.options
    inputs: list[MoveInput] = []
    for move in parsed.moves:
        incoming = options.get(move.in_player_id)
        if incoming is None:
            return failure("NOT_FOUND", "That player is not in the list.", hint="Use search_players.")
        outgoing = options.get(move.out_player_id)
        inputs.append(
            MoveInput(
                out_player_id=move.out_player_id,
                incoming=_incoming(incoming),
                out_name=outgoing.web_name if outgoing else str(move.out_player_id),
                in_name=incoming.web_name,
            )
        )
    slots = [
        SquadSlot(player.id, player.position_id, player.team_id, player.sell) for player in judged.squad
    ]
    inputs = order_moves(slots, inputs, bank=int(snapshot.bank))
    quote = quote_transfers(
        slots, inputs, bank=int(snapshot.bank), free_transfers=int(snapshot.free_transfers)
    )
    moves = [move.as_dict() for move in quote.moves]
    data: dict[str, Any] = {
        "package_legal": quote.legal,
        "horizon": parsed.horizon,
        "moves": moves,
        "free_transfers_used": quote.free_transfers_used,
        "free_transfers_next_week": quote.free_transfers_next_week,
        "hits": quote.hits,
        "hit_cost": quote.hit_cost,
        "bank_after_m": pounds(quote.bank_after),
    }
    notes = ["Moves are checked together as one package.", READ_NOTE, GRADE_NOTE]
    if quote.legal and len(judged.squad) == 15:
        swaps = [(options[move.out_player_id], options[move.incoming.player_id]) for move in inputs]
        package = read_moves(judged.squad, swaps, weeks=parsed.horizon, hits=quote.hits)
        for row, role, (out, into) in zip(moves, package.roles, swaps, strict=True):
            row.update(_judgement(judged, role, out, into))
        data["hit_read"] = HIT_READS[package.hit]
    return ok(data, as_of=lookup_as_of(conn), data_version=ctx.data_version, notes=notes)


def _judgement(judged: Judged, role: MoveRole, out: SquadOption, into: SquadOption) -> dict[str, Any]:
    leaving, arriving = judged.case(out.id), judged.case(into.id)
    return {
        "read": role.read,
        "out_role": _role(role.out_starts, role.weeks),
        "in_role": _role(role.in_starts, role.weeks),
        "out_weeks": tiers(leaving),
        "in_weeks": tiers(arriving),
        "evidence": side_by_side(leaving, arriving),
    }


def _role(starts: int, weeks: int) -> str:
    if starts == 0:
        return "bench"
    return "starts" if starts == weeks else f"starts in {starts} of the next {weeks} gameweeks"


def _incoming(player: SquadOption) -> IncomingPlayer:
    return IncomingPlayer(
        player_id=player.id,
        position_id=player.position_id,
        team_id=player.team_id,
        now_cost=player.cost,
        can_transact=player.can_in,
    )


evaluate_transfers = BoundTool(
    name="evaluate_transfers",
    description=(
        "Check one to five moves as a single package over 1, 3 or 5 gameweeks: legality and budget together, the hit "
        "and whether it is justified, whether each new player would start or sit on the bench, and the evidence on "
        "the two players side by side. Send every move you plan to recommend in one call."
    ),
    args_model=EvaluateTransfersArgs,
    handler=_evaluate,
    timeout_s=15.0,
    long_text_keys=PROSE_KEYS,
    result_token_cap=5000,
)
