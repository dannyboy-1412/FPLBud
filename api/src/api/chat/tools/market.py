from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from api.chat.tools.common import ok
from api.chat.tools.live_market import counts_reset_in, market_copy
from api.chat.tools.reading import lookup_as_of
from api.chat.tools.shape import take
from api.services import market_payload
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.constants import PRICE_PRESSURE_CAVEAT
from fplcore.db.repos import current_season_id

MarketKind = Literal[
    "top_in",
    "top_out",
    "risers",
    "fallers",
    "movers_24h",
    "likely_to_rise",
    "likely_to_fall",
]


class MarketArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: MarketKind | None = None


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = MarketArgs.model_validate(args.model_dump())
    notes = ["Price lists are pressure, not confirmed changes."]
    reset = counts_reset_in(conn, ctx.season_id or current_season_id(conn), ctx.now)
    live = market_copy(reset) if reset is not None else None
    if reset is not None and live is None:
        notes.append(
            f"These counts are from before the GW {reset} deadline, when FPL set them back to zero. "
            "Say they are out of date and cannot tell who moves tonight."
        )
    payload = market_payload(conn, live.players if live else None)
    as_of = live.read_at.isoformat() if live else lookup_as_of(conn)
    keys = (parsed.kind,) if parsed.kind else ("top_in", "top_out", "risers", "fallers")
    data = {key: take(list(payload.get(key) or []), 5) for key in keys}
    return ok(
        {**data, "caveat": payload.get("caveat") or PRICE_PRESSURE_CAVEAT},
        as_of=as_of,
        data_version=ctx.data_version,
        notes=notes,
    )


get_market_movers = BoundTool(
    name="get_market_movers",
    description="Who is being transferred in or out, and who is flagged to rise or fall. Not a confirmed price change.",
    args_model=MarketArgs,
    handler=_run,
)
