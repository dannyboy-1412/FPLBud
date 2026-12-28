"""The eleven, bench and captain FPLBud suggests, with the reasons."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel

from api.chat.tools.common import NoArgs, ok
from api.chat.tools.judging import PROSE_KEYS, Judged, judge
from api.chat.tools.reading import lookup_as_of, no_team, user_snapshot
from fplcore.chat.cache import current_cache
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.lineup import advise_lineup
from fplcore.team_import import TeamSnapshot


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del args
    payload = lineup_payload(ctx, conn)
    if isinstance(payload, ToolResult):
        return payload
    return ok(
        payload,
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            "This is FPLBud's suggestion. The manager has not seen it. If you disagree with it, say why. A change marked close could go either way.",
        ],
    )


def lineup_payload(ctx: ToolContext, conn: Any) -> dict[str, Any] | ToolResult:
    cache = current_cache()
    if cache is not None and cache.lineup_loaded:
        if cache.lineup is None:
            return failure("NO_SOLUTION", "The lineup could not be built.", hint="Use scout_my_squad.")
        return cache.lineup
    payload = _compute(ctx, conn)
    if cache is not None:
        cache.lineup_loaded = True
        cache.lineup = payload if isinstance(payload, dict) else None
    return payload


def _compute(ctx: ToolContext, conn: Any) -> dict[str, Any] | ToolResult:
    snapshot = user_snapshot(ctx, conn)
    if snapshot is None:
        return no_team()
    judged = judge(ctx, conn, snapshot, weeks=1)
    if judged is None or len(judged.squad) != 15:
        return failure("NO_SOLUTION", "The squad is not 15 players.", hint="Import the team again.")
    try:
        advice = advise_lineup(judged.squad, squad_players(snapshot), judged.book)
    except ValueError:
        return failure("NO_SOLUTION", "The lineup could not be built.", hint="Use scout_my_squad.")
    return _body(advice, judged)


def squad_players(snapshot: TeamSnapshot) -> list[dict[str, Any]]:
    """The saved picks in the shape the lineup advice reads: who starts, who is benched, who has the armband."""
    return [
        {
            "element": int(pick["element"]),
            "squad_position": int(pick.get("position") or 99),
            "is_captain": bool(pick.get("is_captain")),
            "is_vice_captain": bool(pick.get("is_vice_captain")),
        }
        for pick in snapshot.picks
    ]


def _body(advice: Mapping[str, Any], judged: Judged) -> dict[str, Any]:
    """The advice in words. Ids get names, and anything that only orders players is left out."""
    return {
        "verdict": advice.get("verdict"),
        "summary": advice.get("summary"),
        "formation": _formation(advice["starters"], judged),
        "xi": _named(advice["starters"], judged),
        "bench": _named(advice["bench"], judged),
        "captain_id": advice["captain_id"],
        "vice_id": advice["vice_id"],
        "changes": [
            {
                **{key: change.get(key) for key in ("out_id", "out_name", "in_id", "in_name", "close")},
                "reasons": _points_made(change.get("reasons")),
                "warnings": _points_made(change.get("warnings")),
            }
            for change in advice.get("changes") or []
        ],
        "captain": [
            {key: option.get(key) for key in ("id", "name", "tier", "is_current", "note")}
            for option in advice.get("captain") or []
        ],
        "captain_close": bool(advice.get("captain_close")),
        "close_calls": [
            {
                "starter": judged.options[int(call["starter_id"])].web_name,
                "bench": judged.options[int(call["bench_id"])].web_name,
            }
            for call in advice.get("close_calls") or []
        ],
    }


def _points_made(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [{"title": item.get("title"), "detail": item.get("detail")} for item in raw if isinstance(item, dict)]


def _named(ids: Iterable[int], judged: Judged) -> list[dict[str, Any]]:
    return [
        {"id": player_id, "name": judged.options[player_id].web_name, "tier": judged.case(player_id).tier(0)}
        for player_id in ids
    ]


def _formation(starters: Iterable[int], judged: Judged) -> str:
    counts = {2: 0, 3: 0, 4: 0}
    for player_id in starters:
        position = judged.options[player_id].position_id
        if position in counts:
            counts[position] += 1
    return "-".join(str(count) for count in counts.values())


get_best_lineup = BoundTool(
    name="get_best_lineup",
    description=(
        "The starting eleven, bench order, captain and vice FPLBud suggests for the next gameweek, what "
        "would change from the current lineup, and the footballing reasons for each change."
    ),
    args_model=NoArgs,
    handler=_run,
    timeout_s=15.0,
    long_text_keys=PROSE_KEYS,
    result_token_cap=3000,
)
