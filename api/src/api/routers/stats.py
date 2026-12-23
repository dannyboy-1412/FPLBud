from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from psycopg import Connection

from api.auth import current_user_short, optional_user
from api.deps import ShortDb, db_conn, get_settings_dep, short_db
from api.limiter import is_super_request, limiter
from api.services import (
    fetch_entry_or_404,
    insights_payload,
    market_payload,
    my_snapshot,
    season_stats_payload,
    squad_stats_payload,
)
from api.weights_query import parse_weights_query
from fplcore.client import FplClient, FplNotFoundError
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.db import stats_repo
from fplcore.models import EntryHistory
from fplcore.settings import Settings

router = APIRouter()


@router.get("/stats/market")
def market(conn: Connection = Depends(db_conn)) -> dict:
    return market_payload(conn)


@router.get("/stats/insights")
def insights(
    position: int | None = Query(default=None, ge=1, le=4),
    weights: str | None = Query(default=None),
    user: dict | None = Depends(optional_user),
    conn: Connection = Depends(db_conn),
) -> dict:
    parsed = parse_weights_query(weights)
    if parsed is not None:
        resolved = parsed
    elif user:
        row = conn.execute(
            "select weights from public.profiles where id = %s", [user["id"]]
        ).fetchone()
        resolved = dict(row["weights"]) if row else dict(DEFAULT_WEIGHTS)
    else:
        resolved = dict(DEFAULT_WEIGHTS)
    return insights_payload(conn, weights=resolved, position=position)


def _saved_profile(conn: Connection, user_id: Any) -> dict[str, Any]:
    profile = conn.execute("select * from public.profiles where id = %s", [user_id]).fetchone()
    if profile is None or not profile["fpl_entry_id"]:
        raise HTTPException(status_code=400, detail="save a team id first")
    return profile


@router.get("/me/stats/squad")
async def my_squad(
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    profile = await db.run(_saved_profile, user["id"])
    entry_id = int(profile["fpl_entry_id"])
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)

    def read(conn: Connection) -> dict[str, Any]:
        snapshot = my_snapshot(conn, user["id"], entry_id, payload, bootstrap)
        return squad_stats_payload(conn, {"picks": snapshot.picks}, dict(profile["weights"]))

    return await db.run(read)


@router.get("/me/stats/season")
@limiter.limit("10/minute", exempt_when=is_super_request)
async def my_season(
    request: Request,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    profile = await db.run(_saved_profile, user["id"])
    entry_id = int(profile["fpl_entry_id"])
    payload, _bootstrap = await fetch_entry_or_404(db, settings, entry_id)
    history = EntryHistory.model_validate(payload["history"])
    finished = [row.event for row in history.current]

    def stored_picks(conn: Connection) -> tuple[list[int], dict[int, dict[str, Any]]]:
        return (
            stats_repo.missing_entry_events(conn, entry_id, finished),
            stats_repo.get_entry_event_picks(conn, entry_id, finished),
        )

    missing, picks_by_event = await db.run(stored_picks)
    fetched: dict[int, dict[str, Any]] = {}
    if missing:
        async with FplClient(settings) as client:
            for event in missing:
                try:
                    picks = await client.entry_picks(entry_id, event)
                except FplNotFoundError:
                    continue
                dump = [p.model_dump(mode="json") for p in picks.picks]
                fetched[event] = {"picks": dump, "active_chip": picks.active_chip}
    picks_by_event.update(fetched)

    def finish(conn: Connection) -> dict[str, Any]:
        for event, stored in fetched.items():
            stats_repo.put_entry_event_picks(conn, entry_id, event, stored["picks"], stored["active_chip"])
        conn.commit()
        captain_ids: list[int] = []
        for _event, stored in picks_by_event.items():
            for pick in stored.get("picks") or []:
                if pick.get("is_captain"):
                    captain_ids.append(int(pick["element"]))
        gameweeks = stats_repo.gameweek_meta_rows(conn)
        crowd_ids = [int(g["most_captained"]) for g in gameweeks if g.get("most_captained")]
        ids = list({*captain_ids, *crowd_ids})
        names = stats_repo.player_names(conn, ids)
        points = stats_repo.player_round_points(conn, ids, finished)
        return season_stats_payload(history, gameweeks, picks_by_event, points, names)

    return await db.run(finish)
