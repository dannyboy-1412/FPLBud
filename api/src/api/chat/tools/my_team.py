from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from api.chat.context import build_context
from api.chat.tools.common import NoArgs, ok
from api.chat.tools.reading import lookup_as_of
from api.services import ranked_players
from fplcore.chat.prompt import ContextView, SquadRow
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import DEFAULT_WEIGHTS


def _player(row: SquadRow, view: ContextView, rated: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.player_id,
        "name": row.name,
        "team": row.team,
        "position": row.position,
        "price_m": row.price_m,
        "tier_next_gw": rated.get("tier"),
        "next_match": rated.get("fixture"),
        "status": row.status,
        "chance": row.chance,
        "captain": row.player_id == view.captain_id,
        "vice": row.player_id == view.vice_id,
    }


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del args
    if not ctx.has_team:
        return failure(
            "NO_TEAM_SAVED",
            "Save a team on the dashboard first.",
            hint="Personalised tools need a saved squad.",
        )
    view = build_context(conn, ctx.user_id, now=ctx.now)
    if not view.has_team:
        return failure(
            "NO_TEAM_SAVED",
            "Save a team on the dashboard first.",
            hint="Personalised tools need a saved squad.",
        )
    ranked = {
        int(row["id"]): row
        for row in ranked_players(conn, weights=ctx.weights or DEFAULT_WEIGHTS, horizon=1)
    }
    return ok(
        {
            "team_name": view.team_name,
            "bank_m": view.bank_m,
            "free_transfers": view.free_transfers,
            "free_transfers_estimated": True,
            "chips_available": view.chips_available,
            "chips_used": view.chips_used,
            "starters": [
                _player(row, view, ranked.get(row.player_id, {})) for row in view.starters
            ],
            "bench": [
                _player(row, view, ranked.get(row.player_id, {})) for row in view.bench
            ],
            "flags": view.flags[:6],
        },
        as_of=lookup_as_of(conn) or view.data_as_of,
        data_version=view.data_version,
        notes=[
            "Free transfers are an estimate.",
            _origin(view),
            "tier_next_gw is how FPLBud rates him for the next gameweek. It is not a reason on its own.",
        ],
    )


def _origin(view: ContextView) -> str:
    if view.lineup_source == "published":
        squad = (
            f"the squad FPL put back after the GW {view.snapshot_gw} Free Hit"
            if view.after_free_hit
            else f"the squad published at the GW {view.snapshot_gw} deadline"
        )
        return (
            f"This is {squad}. FPL hides later transfers, lineup "
            "and captain changes. The manager can send their current lineup from the Team page."
        )
    return f"This is the manager's current lineup for GW {view.lineup_gw}, not yet published by FPL."


get_my_team = BoundTool(
    name="get_my_team",
    description="The user's saved squad, bank, free transfers and flags. Does not include the FPL entry id.",
    args_model=NoArgs,
    handler=_run,
)
