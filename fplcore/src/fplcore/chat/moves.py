"""Whether a set of transfers is legal, what it costs, and what it does to the eleven, in words.

The ratings that order players stay in here. What leaves is a role and a reading, never a number to add up.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import permutations
from typing import Literal

from fplcore.constants import MAX_FREE_TRANSFERS
from fplcore.projections import SquadOption
from fplcore.reasons import CLOSE_WEEK
from fplcore.rules import IncomingPlayer, SquadSlot, check_transfer
from fplcore.squad_value import best_lineup

HIT_POINTS = 4

Reading = Literal["clear_upgrade", "slight", "level", "downgrade", "bench_only"]
HitReading = Literal["none", "justified", "hard_to_justify", "not_justified"]

# How much better the eleven must be, per gameweek, on the scale the ratings are fitted to.
# The Team page uses the same two marks, so the chat and the page call a move the same thing.
_CLEAR, _SLIGHT = 0.6, CLOSE_WEEK


@dataclass(frozen=True)
class MoveInput:
    out_player_id: int
    incoming: IncomingPlayer
    out_name: str
    in_name: str


@dataclass(frozen=True)
class MoveQuote:
    out_player_id: int
    in_player_id: int
    out_name: str
    in_name: str
    legal: bool
    code: str | None
    message: str

    def as_dict(self) -> dict[str, object]:
        return {
            "out_player_id": self.out_player_id,
            "in_player_id": self.in_player_id,
            "out_name": self.out_name,
            "in_name": self.in_name,
            "legal": self.legal,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class TransferQuote:
    moves: list[MoveQuote]
    free_transfers_used: int
    free_transfers_next_week: int
    hits: int
    bank_after: int

    @property
    def legal(self) -> bool:
        return all(move.legal for move in self.moves)

    @property
    def hit_cost(self) -> int:
        return self.hits * HIT_POINTS


def quote_transfers(
    squad: list[SquadSlot],
    moves: list[MoveInput],
    *,
    bank: int,
    free_transfers: int,
    team_limit: int = 3,
) -> TransferQuote:
    """Apply each move in order. Bank and club counts change only after a legal sale."""
    current = list(squad)
    cash = bank
    quoted: list[MoveQuote] = []
    made = 0
    for move in moves:
        verdict = check_transfer(current, move.out_player_id, move.incoming, bank=cash, team_limit=team_limit)
        quoted.append(
            MoveQuote(
                out_player_id=move.out_player_id,
                in_player_id=move.incoming.player_id,
                out_name=move.out_name,
                in_name=move.in_name,
                legal=verdict.legal,
                code=verdict.code,
                message=verdict.message,
            )
        )
        if verdict.legal:
            made += 1
            cash, current = _apply(current, move, cash)
    free = max(free_transfers, 0)
    used = min(made, free)
    return TransferQuote(
        moves=quoted,
        free_transfers_used=used,
        free_transfers_next_week=min(MAX_FREE_TRANSFERS, free - used + 1),
        hits=made - used,
        bank_after=cash,
    )


def order_moves(
    squad: list[SquadSlot], moves: list[MoveInput], *, bank: int, team_limit: int = 3
) -> list[MoveInput]:
    """An order in which every move is legal, or the given order when there is none.

    FPL checks a set of transfers together, so a sale later in the list can pay for an earlier buy.
    """
    for order in permutations(moves):
        current, cash = list(squad), bank
        for move in order:
            verdict = check_transfer(current, move.out_player_id, move.incoming, bank=cash, team_limit=team_limit)
            if not verdict.legal:
                break
            cash, current = _apply(current, move, cash)
        else:
            return list(order)
    return moves


def _apply(squad: list[SquadSlot], move: MoveInput, bank: int) -> tuple[int, list[SquadSlot]]:
    outgoing = next(slot for slot in squad if slot.player_id == move.out_player_id)
    cash = bank + outgoing.sell - move.incoming.now_cost
    kept = [slot for slot in squad if slot.player_id != move.out_player_id]
    kept.append(
        SquadSlot(
            player_id=move.incoming.player_id,
            position_id=move.incoming.position_id,
            team_id=move.incoming.team_id,
            sell=move.incoming.now_cost,
        )
    )
    return cash, kept


@dataclass(frozen=True)
class MoveRole:
    """What one move does to the eleven, with the other moves already made."""

    # Gameweeks in the window the sold player would have started, and the new one would start.
    out_starts: int
    in_starts: int
    weeks: int
    read: Reading


@dataclass(frozen=True)
class PackageRead:
    roles: list[MoveRole]
    hit: HitReading


def read_moves(
    squad: Sequence[SquadOption],
    swaps: Sequence[tuple[SquadOption, SquadOption]],
    *,
    weeks: int,
    hits: int,
) -> PackageRead:
    """Judge legal moves by the eleven before and after, never by the gap between two players.

    Swapping a player who would sit on the bench changes nothing here, however far apart the two are.
    """
    before = [set(best_lineup(squad, week).starters) for week in range(weeks)]
    after_squad = _swapped(squad, swaps)
    after = [set(best_lineup(after_squad, week).starters) for week in range(weeks)]
    whole = _strength(after_squad, weeks)
    roles = []
    for index, (out, into) in enumerate(swaps):
        others = [*swaps[:index], *swaps[index + 1 :]]
        step = (whole - _strength(_swapped(squad, others), weeks)) / weeks
        in_starts = sum(into.id in eleven for eleven in after)
        roles.append(
            MoveRole(
                out_starts=sum(out.id in eleven for eleven in before),
                in_starts=in_starts,
                weeks=weeks,
                read=_reading(step, in_starts),
            )
        )
    return PackageRead(roles, _hit_reading(whole - _strength(squad, weeks), hits))


def _reading(step: float, in_starts: int) -> Reading:
    if in_starts == 0:
        return "bench_only"
    if step >= _CLEAR:
        return "clear_upgrade"
    if step >= _SLIGHT:
        return "slight"
    return "level" if step > -_SLIGHT else "downgrade"


def _hit_reading(better_by: float, hits: int) -> HitReading:
    if hits == 0:
        return "none"
    cost = hits * HIT_POINTS
    if better_by >= cost * 1.25:
        return "justified"
    return "hard_to_justify" if better_by >= cost * 0.75 else "not_justified"


def _strength(squad: Sequence[SquadOption], weeks: int) -> float:
    by_id = {player.id: player for player in squad}
    return sum(
        _week(by_id[player_id], week) for week in range(weeks) for player_id in best_lineup(squad, week).starters
    )


def _week(player: SquadOption, week: int) -> float:
    return float(player.proj[week]) if week < len(player.proj) else 0.0


def _swapped(
    squad: Sequence[SquadOption], swaps: Sequence[tuple[SquadOption, SquadOption]]
) -> list[SquadOption]:
    gone = {out.id for out, _ in swaps}
    return [player for player in squad if player.id not in gone] + [
        replace(into, in_squad=True) for _, into in swaps
    ]
