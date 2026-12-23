"""This gameweek's transfer advice: what to do, what it is worth, and why.

The search decides. Nothing here changes the decision, it only explains it. Points hits are never
suggested.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from fplcore.constants import MAX_FREE_TRANSFERS
from fplcore.player_case import CaseBook, PlayerCase
from fplcore.projections import SquadOption
from fplcore.reasons import Reason, joined, payoff_odds, points_text, reasons_for, warnings_for
from fplcore.squad_value import best_lineup, build_pool, squad_values
from fplcore.transfer_search import (
    HORIZON,
    TEAM_LIMIT,
    TUNING,
    SearchResult,
    TransferSet,
    can_buy,
    recommended,
    search_transfers,
)

PLAN_HORIZON = HORIZON
# Bumped when the transfer rules or the stored shape change, so a stored plan is rebuilt.
TRANSFER_RULES_VERSION = 7
# The recommendation, the roll and two other ideas.
MAX_SHOWN_OPTIONS = 4
# Points better than waiting a week before a move is called strong or good.
STRONG_EDGE = 2.0
GOOD_EDGE = 1.0
# Other buys compared with the one suggested.
_RIVALS_IN_BUDGET = 2
_RIVALS_PER_POSITION = 30


def transfer_cache_hash(
    player_ids: list[int],
    weights: dict[str, Any],
    free_transfers: int,
    bank: int,
    selling_prices: dict[Any, Any],
) -> str:
    """Which question a stored plan answers. `inputs_hash` says whether the answer is still current."""
    body = {
        "players": sorted(int(player_id) for player_id in player_ids),
        "weights": weights or {},
        "free_transfers": int(free_transfers),
        "bank": int(bank),
        "selling": {str(int(key)): int(value) for key, value in selling_prices.items()},
        "rules": TRANSFER_RULES_VERSION,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def inputs_hash(options: Sequence[SquadOption], *extra: Any) -> str:
    """Changes with any projection, price or injury flag, so advice never outlives the news it was built on."""
    rows = sorted(
        (
            option.id,
            option.cost,
            option.sell,
            option.in_squad,
            can_buy(option),
            [round(float(points), 3) for points in option.proj],
            [option.projection.chance_of_playing_next_round, option.projection.status, option.projection.news]
            if option.projection
            else None,
        )
        for option in options
    )
    encoded = json.dumps([rows, *extra], separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def stored_is_current(payload: Mapping[str, Any] | None, inputs: str) -> bool:
    return payload is not None and payload.get("inputs") == inputs


@dataclass(frozen=True)
class _Context:
    """What every option is described against."""

    result: SearchResult
    options: Mapping[int, SquadOption]
    book: CaseBook
    weeks: int
    free_transfers: int

    @property
    def gameweeks(self) -> list[int]:
        return list(self.book.data.gameweeks[: self.weeks])

    def edge(self, item: TransferSet) -> float:
        """Points better than waiting a week and using the transfer then."""
        return item.planned - self.result.roll.planned

    def gain(self, item: TransferSet) -> float:
        return sum(item.by_gw) - sum(self.result.roll.by_gw)


def advise_transfers(
    options: Sequence[SquadOption], *, bank: int, free_transfers: int, book: CaseBook
) -> dict[str, Any]:
    """The advice as the page shows it."""
    available = max(0, min(MAX_FREE_TRANSFERS, int(free_transfers)))
    result = search_transfers(options, bank=bank, free_transfers=available)
    context = _Context(result, {option.id: option for option in options}, book, PLAN_HORIZON, available)
    chosen = recommended(result)
    shown = _shown(result, chosen)
    described = [_option(context, item, chosen) for item in shown]
    first = next(item for item in described if item["chosen"])
    mentioned = {
        player_id
        for option in described
        for move in option["moves"]
        for player_id in (move["out_id"], move["in_id"], *(rival["id"] for rival in move["rivals"]))
    }
    return {
        "action": first["action"],
        "free_transfers": available,
        "bank": int(bank),
        "gameweeks": context.gameweeks,
        "verdict": _verdict(context, chosen),
        "headline": _headline(context, chosen),
        "summary": first["summary"],
        "options": described,
        "players": {str(player_id): book[player_id].card() for player_id in sorted(mentioned)},
        "source": "projection",
    }


def _shown(result: SearchResult, chosen: TransferSet) -> list[TransferSet]:
    """The recommendation, the roll, the best set of another size, then sets that sell somebody different."""
    shown = [chosen] if chosen is result.roll else [chosen, result.roll]
    if chosen.moves:
        other_size = next((item for item in result.sets if len(item.moves) != len(chosen.moves)), None)
        shown += [other_size] if other_size else []
    sales = {frozenset(out for out, _ in item.moves) for item in shown}
    for item in result.sets:
        if len(shown) >= MAX_SHOWN_OPTIONS:
            break
        outs = frozenset(out for out, _ in item.moves)
        if outs not in sales:
            sales.add(outs)
            shown.append(item)
    return shown


def _verdict(context: _Context, chosen: TransferSet) -> str:
    if chosen.moves:
        # A move that only pays off through next week's plan is never better than its own gain.
        edge = min(context.edge(chosen), context.gain(chosen))
        return "strong" if edge >= STRONG_EDGE else "good" if edge >= GOOD_EDGE else "close"
    best = context.result.sets[0] if context.result.sets else None
    if best is None or context.edge(best) <= 0:
        return "hold"
    return "close"


def _trade(context: _Context, moves: Sequence[tuple[int, int]]) -> str:
    names = context.options
    return joined([f"{names[out].web_name} for {names[into].web_name}" for out, into in moves])


def _horizon(context: _Context) -> str:
    return f"the next {context.weeks} gameweeks"


def _transfers(count: int) -> str:
    return "1 free transfer" if count == 1 else f"{count} free transfers"


def _next_free(context: _Context, used: int) -> int:
    return min(context.free_transfers - used + 1, MAX_FREE_TRANSFERS)


def _headline(context: _Context, chosen: TransferSet) -> str:
    if chosen.moves:
        return f"Sell {_trade(context, chosen.moves)}"
    if context.free_transfers == 0:
        return "No free transfer this week"
    return "Save your free transfer" if context.free_transfers == 1 else "Save your free transfers"


def _summary(context: _Context, item: TransferSet, chosen: TransferSet) -> str:
    if item.moves:
        return _move_summary(context, item)
    free_next = _next_free(context, 0)
    if chosen.moves:
        text = f"Waiting a week is {points_text(context.edge(chosen))} worse than the recommended move"
        return f"{text}. You would have {_transfers(free_next)} in GW{context.gameweeks[0] + 1}."
    if context.free_transfers == 0:
        return f"You start GW{context.gameweeks[0] + 1} with {_transfers(free_next)}."
    best = context.result.sets[0] if context.result.sets else None
    if best is None:
        return "No transfer fits your budget."
    gain = context.gain(best)
    trade = _trade(context, best.moves)
    if gain <= 0.05:
        text = f"The best move is {trade}, and it does not improve your team over {_horizon(context)}."
    else:
        text = f"The best move is {trade}. It adds {points_text(gain)} over {_horizon(context)}."
        if context.edge(best) > 0:
            text += " That is too close to the value of waiting to act on."
        else:
            text += " Waiting is worth more."
    if context.free_transfers >= MAX_FREE_TRANSFERS:
        return f"{text} Five is the most you can hold, so waiting loses one."
    return f"{text} You would have {_transfers(free_next)} in GW{context.gameweeks[0] + 1}."


def _move_summary(context: _Context, item: TransferSet) -> str:
    gain, edge = context.gain(item), context.edge(item)
    if gain > 0.05:
        text = f"Adds {points_text(gain)} to your team over {_horizon(context)}"
    else:
        text = f"Adds nothing to your team over {_horizon(context)}"
    if context.free_transfers >= MAX_FREE_TRANSFERS and len(item.moves) == 1:
        return f"{text}. You already hold five free transfers, so using one costs nothing."
    if edge > gain + 0.05 and item.next_moves:
        return f"{text} and sets up next week's move. Together they are {points_text(edge)} better than waiting."
    if edge >= 0.05:
        return f"{text}. That is {points_text(edge)} better than waiting a week."
    if edge <= -0.05:
        return f"{text}. Waiting a week is {points_text(edge)} better."
    return f"{text}. Waiting a week is worth about the same."


def _option(context: _Context, item: TransferSet, chosen: TransferSet) -> dict[str, Any]:
    book, weeks = context.book, context.weeks
    squad = [context.options[player_id] for player_id in item.squad_ids]
    lineups = [best_lineup(squad, week) for week in range(weeks)]
    first = lineups[0]
    outs, ins = [out for out, _ in item.moves], [into for _, into in item.moves]
    return {
        "action": "transfer" if item.moves else "roll",
        "chosen": item is chosen,
        "summary": _summary(context, item, chosen),
        "gain": round(context.gain(item), 2),
        "edge": round(context.edge(item), 2),
        "odds": round(payoff_odds([book[i] for i in ins], [book[i] for i in outs], weeks), 2) if ins else None,
        "by_gw": [
            {"gw": gw, "points": round(points, 2), "roll": round(roll, 2)}
            for gw, points, roll in zip(context.gameweeks, item.by_gw, context.result.roll.by_gw, strict=True)
        ],
        "bank_after": item.bank_after,
        "free_next": _next_free(context, len(item.moves)),
        "next_moves": [
            {"out_name": context.options[out].web_name, "in_name": context.options[into].web_name}
            for out, into in item.next_moves
        ],
        "moves": [_move(context, item, squad, out, into) for out, into in item.moves],
        "warnings": [warning.to_dict() for warning in _set_warnings(context, item)],
        "starters": list(first.starters),
        "bench": list(first.bench),
        "captain_id": first.captain_id,
        "vice_id": first.vice_id,
    }


def _set_warnings(context: _Context, item: TransferSet) -> list[Reason]:
    if not item.moves:
        return []
    left = context.free_transfers - len(item.moves)
    if left or context.free_transfers == 0:
        return []
    text = "It is your only one" if context.free_transfers == 1 else f"It takes all {context.free_transfers}"
    detail = f"{text}. If somebody gets hurt before the deadline, a replacement costs 4 points."
    return [Reason("last_transfer", "Leaves no free transfer this week", detail, 0.0)]


def _move(
    context: _Context, item: TransferSet, squad: Sequence[SquadOption], out_id: int, in_id: int
) -> dict[str, Any]:
    book, weeks = context.book, context.weeks
    out, into = book[out_id], book[in_id]
    before = [context.options[player_id] for player_id in context.result.roll.squad_ids]
    was = [best_lineup(before, week) for week in range(weeks)]
    now = [best_lineup(squad, week) for week in range(weeks)]
    role = {
        "out_starts": sum(out_id in lineup.starters for lineup in was),
        "in_starts": sum(in_id in lineup.starters for lineup in now),
        "in_captain": sum(in_id == lineup.captain_id for lineup in now),
    }
    reasons = reasons_for(out, into, weeks)
    warnings = warnings_for(out, into, weeks)
    if role["in_captain"]:
        captained = [gw for gw, lineup in zip(context.gameweeks, now, strict=True) if lineup.captain_id == in_id]
        text = joined([f"GW{gw}" for gw in captained])
        reasons.insert(1, Reason("captain", "Gives you a new captain", f"Your best captain in {text}.", 0.0))
    freed = out.option.sell - into.option.cost
    if freed >= 3:
        reasons.append(_money(context, item, freed))
    if role["in_starts"] == 0:
        warnings.insert(0, Reason("role", f"{into.name} would be on your bench", "This only improves your cover.", 0.0))
    if sum(option.team_id == into.option.team_id for option in squad) >= TEAM_LIMIT:
        detail = "Three from one club is the limit, so you cannot add another."
        warnings.append(Reason("club", f"Your third {into.team} player", detail, 0.0))
    return {
        "out_id": out_id,
        "in_id": in_id,
        "out_name": out.name,
        "in_name": into.name,
        "gain": round(into.points(weeks) - out.points(weeks), 2),
        "odds": round(payoff_odds([into], [out], weeks), 2),
        "freed": freed,
        **role,
        "reasons": [reason.to_dict() for reason in reasons],
        "warnings": [warning.to_dict() for warning in warnings],
        "rivals": _rivals(context, item, out, into),
    }


def _money(context: _Context, item: TransferSet, freed: int) -> Reason:
    detail = f"Leaves {_price(item.bank_after)} in the bank."
    dearest = max(item.next_moves, key=lambda move: _step_up(context, move), default=None)
    if dearest is not None and _step_up(context, dearest) > 0:
        out, into = (context.options[player_id].web_name for player_id in dearest)
        detail += f" That helps you go from {out} to {into} next week."
    return Reason("money", f"Frees {_price(freed)}", detail, 0.0)


def _step_up(context: _Context, move: tuple[int, int]) -> int:
    out, into = move
    return context.options[into].cost - context.options[out].sell


def _price(tenths: int) -> str:
    return f"£{tenths / 10:.1f}m"


def _rivals(context: _Context, item: TransferSet, out: PlayerCase, into: PlayerCase) -> list[dict[str, Any]]:
    """The next best buys for the same place, and what counts against each of them."""
    weeks = context.weeks
    squad = [context.options[player_id] for player_id in item.squad_ids]
    held = {option.id for option in squad} | {out.id}
    field = [
        option
        for option in context.options.values()
        if option.position_id == into.option.position_id and option.id not in held and can_buy(option)
    ]
    field.sort(key=lambda option: (-sum(option.proj[:weeks]), option.cost, option.id))
    field = field[:_RIVALS_PER_POSITION]
    if not field:
        return []
    pool = build_pool([*squad, *field], weeks)
    squads = np.repeat(np.arange(len(squad))[None, :], len(field), axis=0)
    squads[:, next(at for at, option in enumerate(squad) if option.id == into.id)] = len(squad) + np.arange(len(field))
    values = squad_values(pool, squads) @ (TUNING.decay ** np.arange(weeks, dtype=float))
    ranked = [field[int(at)] for at in np.argsort(-values, kind="stable")]

    budget = into.option.cost + item.bank_after
    clubs = [option.team_id for option in squad if option.id != into.id]
    found: list[dict[str, Any]] = []
    in_reach = [o for o in ranked if o.cost <= budget and clubs.count(o.team_id) < TEAM_LIMIT]
    for option in in_reach[:_RIVALS_IN_BUDGET]:
        gap = into.points(weeks) - sum(option.proj[:weeks])
        note = f"{gap:.1f} fewer points" if gap >= 0.05 else "Fits your team less well"
        found.append(_rival(option, weeks, "in_budget", note))
    better = sum(into.option.proj[:weeks])
    for option in ranked:
        if sum(option.proj[:weeks]) <= better or option in in_reach:
            continue
        if option.cost > budget:
            note = f"{_price(option.cost - budget)} too expensive"
            found.append(_rival(option, weeks, "too_expensive", note))
        else:
            found.append(_rival(option, weeks, "club_limit", "You already have three from that club"))
        break
    return found


def _rival(option: SquadOption, weeks: int, kind: str, note: str) -> dict[str, Any]:
    return {
        "id": option.id,
        "name": option.web_name,
        "points": round(sum(option.proj[:weeks]), 2),
        "kind": kind,
        "note": note,
    }
