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

from fplcore.constants import LAST_GAMEWEEK, MAX_FREE_TRANSFERS
from fplcore.player_case import CaseBook, PlayerCase
from fplcore.projections import SquadOption
from fplcore.reasons import Reason, is_close, joined, reasons_for, shortfall, warnings_for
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
TRANSFER_RULES_VERSION = 8
# The recommendation, the roll and two other ideas.
MAX_SHOWN_OPTIONS = 4
# Better than waiting a week by this much rating before a move is called strong or good.
STRONG_EDGE = 2.0
GOOD_EDGE = 1.0
# One player ahead of another by this much rating a gameweek is a clear upgrade.
_CLEAR_WEEK = 0.6
# A gameweek has to change by this much to be called better or worse.
_WEEK_CHANGE = 0.25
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
    """Changes with any rating, price or injury flag, so advice never outlives the news it was built on."""
    rows = sorted(
        (
            option.id,
            option.cost,
            option.sell,
            option.in_squad,
            can_buy(option),
            [round(float(rating), 3) for rating in option.proj],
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
        """How much better than waiting a week and using the transfer then."""
        return item.planned - self.result.roll.planned

    def gain(self, item: TransferSet) -> float:
        return sum(item.by_gw) - sum(self.result.roll.by_gw)


def advise_transfers(
    options: Sequence[SquadOption], *, bank: int, free_transfers: int, book: CaseBook
) -> dict[str, Any]:
    """The advice as the page shows it."""
    available = max(0, min(MAX_FREE_TRANSFERS, int(free_transfers)))
    # Fewer than usual at the very end of the season.
    weeks = min(PLAN_HORIZON, len(book.data.gameweeks))
    result = search_transfers(options, bank=bank, free_transfers=available, horizon=weeks)
    context = _Context(result, {option.id: option for option in options}, book, weeks, available)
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
        "verdict": first["verdict"],
        "headline": _headline(context, chosen),
        "summary": first["summary"],
        "options": described,
        "players": {str(player_id): book[player_id].card() for player_id in sorted(mentioned)},
        "source": "rating",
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


def _verdict(context: _Context, item: TransferSet, chosen: TransferSet) -> str:
    if item.moves:
        # A move that only pays off through next week's plan is never better than its own gain.
        edge = min(context.edge(item), context.gain(item))
        if edge <= 0 or (item is not chosen and not chosen.moves):
            return "close" if edge > 0 else "hold"
        return "strong" if edge >= STRONG_EDGE else "good" if edge >= GOOD_EDGE else "close"
    best = context.result.sets[0] if context.result.sets else None
    return "close" if item is chosen and best is not None and context.edge(best) > 0 else "hold"


def _trade(context: _Context, moves: Sequence[tuple[int, int]]) -> str:
    names = context.options
    return joined([f"{names[out].web_name} for {names[into].web_name}" for out, into in moves])


def _horizon(context: _Context) -> str:
    return "this gameweek" if context.weeks == 1 else f"the next {context.weeks} gameweeks"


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
    last = context.gameweeks[0] >= LAST_GAMEWEEK
    later = "" if last else f" You would have {_transfers(free_next)} in GW{context.gameweeks[0] + 1}."
    if chosen.moves:
        edge = context.edge(chosen)
        size = "clearly" if edge >= STRONG_EDGE else "a little" if edge >= GOOD_EDGE else "only just"
        return f"Waiting is {size} worse than the recommended move.{later}"
    if context.free_transfers == 0 and last:
        return "This is the last gameweek."
    if context.free_transfers == 0:
        return f"You start GW{context.gameweeks[0] + 1} with {_transfers(free_next)}."
    best = context.result.sets[0] if context.result.sets else None
    if best is None:
        return "No transfer fits your budget."
    trade = _trade(context, best.moves)
    if context.gain(best) <= 0.05:
        text = f"The best move is {trade}, and it does not improve your team over {_horizon(context)}."
    elif context.edge(best) > 0:
        text = f"The best move is {trade}. It helps, but not by enough to spend a transfer on."
    else:
        text = f"The best move is {trade}. It helps a little, and keeping the transfer helps more."
    if context.free_transfers >= MAX_FREE_TRANSFERS:
        return f"{text} Five is the most you can hold, so waiting loses one."
    return f"{text}{later}"


def _move_summary(context: _Context, item: TransferSet) -> str:
    gain, edge = context.gain(item), context.edge(item)
    better = [week["gw"] for week in _weeks(context, item) if week["change"] == "up"]
    if better and context.weeks == 1:
        text = "Your best 11 gets stronger this gameweek"
    elif len(better) == context.weeks:
        text = f"Your best 11 gets stronger in each of {_horizon(context)}"
    elif better:
        text = f"Your best 11 gets stronger in {joined([f'GW{gw}' for gw in better])}"
    elif gain > 0.05:
        text = f"Your team gets slightly stronger over {_horizon(context)}"
    else:
        text = f"Your team is no stronger over {_horizon(context)}"
    if context.gameweeks[0] >= LAST_GAMEWEEK:
        return f"{text}. There is no next week to save a transfer for."
    if context.free_transfers >= MAX_FREE_TRANSFERS and len(item.moves) == 1:
        return f"{text}. You already hold five free transfers, so using one costs nothing."
    if edge > gain + 0.05 and item.next_moves:
        return f"{text}, and it sets up next week's move."
    if edge >= GOOD_EDGE:
        return f"{text}. Doing it now beats waiting a week."
    if edge >= 0.05:
        return f"{text}. It is only just better than waiting a week."
    if edge <= -0.05:
        return f"{text}. Waiting a week is better."
    return f"{text}. Waiting a week is about as good."


def _weeks(context: _Context, item: TransferSet) -> list[dict[str, Any]]:
    """Whether the best 11 gets better each gameweek, against making no move."""
    found = []
    for gw, rating, roll in zip(context.gameweeks, item.by_gw, context.result.roll.by_gw, strict=True):
        change = rating - roll
        found.append({"gw": gw, "change": "up" if change >= _WEEK_CHANGE else "down" if change <= -_WEEK_CHANGE else "same"})
    return found


def _option(context: _Context, item: TransferSet, chosen: TransferSet) -> dict[str, Any]:
    squad = [context.options[player_id] for player_id in item.squad_ids]
    first = best_lineup(squad, 0)
    return {
        "action": "transfer" if item.moves else "roll",
        "chosen": item is chosen,
        "summary": _summary(context, item, chosen),
        "verdict": _verdict(context, item, chosen),
        "weeks": _weeks(context, item),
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


def _strength(out: PlayerCase, into: PlayerCase, weeks: int) -> str:
    gap = into.rating(weeks) - out.rating(weeks)
    if gap >= _CLEAR_WEEK * weeks:
        return "clear"
    if is_close(out, into, weeks):
        return "level"
    return "slight" if gap > 0 else "worse"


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
        warnings.append(Reason("club", f"Your third {into.club.short} player", detail, 0.0))
    return {
        "out_id": out_id,
        "in_id": in_id,
        "out_name": out.name,
        "in_name": into.name,
        "close": is_close(out, into, weeks),
        "strength": _strength(out, into, weeks),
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
        rival = context.book[option.id]
        ahead = rival.rating(weeks) >= into.rating(weeks)
        note = "Fits the rest of your team less well" if ahead else shortfall(rival, into, weeks)
        found.append(_rival(rival, weeks, "in_budget", note))
    better = sum(into.option.proj[:weeks])
    for option in ranked:
        if sum(option.proj[:weeks]) <= better or option in in_reach:
            continue
        if option.cost > budget:
            note = f"{_price(option.cost - budget)} too expensive"
            found.append(_rival(context.book[option.id], weeks, "too_expensive", note))
        else:
            found.append(_rival(context.book[option.id], weeks, "club_limit", "You already have three from that club"))
        break
    return found


def _rival(player: PlayerCase, weeks: int, kind: str, note: str) -> dict[str, Any]:
    return {"id": player.id, "name": player.name, "tier": player.tier_over(weeks), "kind": kind, "note": note}
