from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from api.chat.tools.common import ok
from api.chat.tools.reading import lookup_as_of
from api.chat.tools.shape import take
from api.services import insights_payload, squad_stats_payload
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.db import chat_repo
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import current_player_rows
from fplcore.stats.insights import set_piece_takers

InsightView = Literal[
    "in_form",
    "differentials",
    "defensive",
    "bonus",
    "set_pieces",
    "squad",
    "availability",
    "injuries",
]


SHOWN_INJURIES = 20


class InsightArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: InsightView


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = InsightArgs.model_validate(args.model_dump())
    weights = ctx.weights or DEFAULT_WEIGHTS
    view = parsed.view
    if view == "squad":
        if not ctx.has_team:
            return failure("NO_TEAM_SAVED", "Save a team on the dashboard first.")
        snapshot = chat_repo.latest_snapshot(conn, ctx.user_id)
        if snapshot is None:
            return failure("NO_TEAM_SAVED", "Save a team on the dashboard first.")
        payload = squad_stats_payload(conn, snapshot, weights)
        return ok(
            {
                "most_captained": _crowd(payload.get("captaincy")),
                "template_threats": take(list(payload.get("template_threats") or [])),
                "differentials": take(list(payload.get("differentials") or [])),
                "ownership": payload.get("ownership"),
            },
            as_of=lookup_as_of(conn),
            data_version=ctx.data_version,
        )
    if view == "availability":
        snapshot = chat_repo.latest_snapshot(conn, ctx.user_id) if ctx.has_team else None
        flags = list((snapshot or {}).get("flags") or [])[:6]
        return ok({"flags": flags}, as_of=lookup_as_of(conn), data_version=ctx.data_version)
    if view == "injuries":
        return ok(
            {"players": _injuries(conn, ctx.season_id)},
            as_of=lookup_as_of(conn),
            data_version=ctx.data_version,
            notes=[f"The {SHOWN_INJURIES} most-owned flagged players in the league, not only the user's squad."],
        )
    if view == "set_pieces":
        return ok(
            {"clubs": [_takers(club) for club in set_piece_takers(current_player_rows(conn))]},
            as_of=lookup_as_of(conn),
            data_version=ctx.data_version,
            notes=["FPL's own order for every club, first choice first. State it as it is. No web search is needed."],
        )
    payload = insights_payload(conn, weights=weights)
    return ok(
        {view: take(list(payload.get(view) or []))},
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
    )


def _crowd(captaincy: object) -> dict[str, Any] | None:
    crowd = captaincy.get("crowd") if isinstance(captaincy, dict) else None
    if not isinstance(crowd, dict) or crowd.get("id") is None:
        return None
    return {"id": int(crowd["id"]), "name": crowd.get("web_name"), "team": crowd.get("team_short")}


def _takers(club: dict[str, Any]) -> dict[str, Any]:
    kinds = ("penalties", "corners", "freekicks")
    return {
        "team": club["team_short"],
        **{kind: [{"id": row["id"], "name": row["web_name"]} for row in club[kind]] for kind in kinds},
    }


def _injuries(conn: Any, season_id: str | None) -> list[dict[str, Any]]:
    try:
        season = season_id or current_season_id(conn)
    except RuntimeError:
        return []
    rows = conn.execute(
        """
        select p.id, p.web_name, p.status, p.chance_of_playing_next_round, p.news,
               t.short_name as team_short
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.status in ('d', 'i', 's', 'u')
         order by p.selected_by_percent desc, p.web_name
         limit %s
        """,
        [season, SHOWN_INJURIES],
    ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "name": row["web_name"],
            "team": row["team_short"],
            "status": row["status"],
            "chance": row["chance_of_playing_next_round"],
            "news": row["news"] or "",
        }
        for row in rows
    ]


get_insights = BoundTool(
    name="get_insights",
    description="Shortlists. view is in_form, differentials, defensive, bonus, set_pieces, squad, availability or injuries.",
    args_model=InsightArgs,
    handler=_run,
    result_token_cap=4000,
)
