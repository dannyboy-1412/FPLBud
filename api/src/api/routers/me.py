from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from psycopg import Connection
from psycopg.types.json import Json
from pydantic import BaseModel, Field

from api.auth import current_user, current_user_short
from api.deps import ShortDb, db_conn, get_settings_dep, short_db
from api.limiter import is_super_request, limiter
from api.services import (
    build_suggested_transfers,
    build_suggested_xi,
    fetch_entry_or_404,
    my_snapshot,
    public_team_with_reason,
)
from api.worker import kickoff
from fplcore.agent.queue import enqueue_run
from fplcore.constants import DEFAULT_WEIGHTS, MAX_FREE_TRANSFERS
from fplcore.current_team import CURRENT_TEAM_KEY, CurrentPick, CurrentTeam
from fplcore.db.repos import (
    clear_current_team,
    current_season_id,
    get_current_team,
    put_current_team,
    save_snapshot,
)
from fplcore.lineup import LineupRejected, check_picks
from fplcore.models import BootstrapStatic
from fplcore.settings import Settings
from fplcore.team_import import TeamSnapshot

router = APIRouter()


class MeUpdate(BaseModel):
    weights: dict[str, float] | None = None
    default_horizon: int | None = Field(default=None, ge=1, le=5)
    max_hits: int | None = Field(default=None, ge=0, le=3)


class TeamBody(BaseModel):
    entry_id: int = Field(gt=0)


class CurrentTeamBody(BaseModel):
    entry_id: int = Field(gt=0)
    source: Literal["fpl", "manual"]
    picks: list[CurrentPick] = Field(min_length=15, max_length=15)
    bank: int | None = Field(default=None, ge=0, le=10_000)
    free_transfers: int | None = Field(default=None, ge=0, le=MAX_FREE_TRANSFERS)
    active_chip: Literal["wildcard", "freehit", "bboost", "3xc"] | None = None


class ImportBody(BaseModel):
    overrides: dict[str, Any] | None = None


def _latest_run_id(conn: Connection, user_id: Any, entry_id: int | None) -> int | None:
    row = conn.execute(
        """
        select id from agent_runs
         where user_id = %s and (%s::int is null or entry_id = %s)
         order by created_at desc limit 1
        """,
        [user_id, entry_id, entry_id],
    ).fetchone()
    return int(row["id"]) if row else None


def _saved_entry(conn: Connection, user_id: Any) -> int:
    profile = conn.execute("select fpl_entry_id from public.profiles where id = %s", [user_id]).fetchone()
    if not profile or not profile["fpl_entry_id"]:
        raise HTTPException(status_code=400, detail="save a team id first")
    return int(profile["fpl_entry_id"])


def _save_and_enqueue(conn: Connection, user_id: Any, entry_id: int, snapshot: TeamSnapshot) -> int:
    """Store the changed lineup where chat and the agent read it, and queue a plan for it."""
    stored = save_snapshot(conn, snapshot, user_id)
    # A run already under way is for the lineup this one replaces, and only one can be active.
    # The worker stops when it finds its row is no longer running.
    conn.execute(
        """
        update agent_runs set status = 'cancelled', finished_at = now()
         where user_id = %s and entry_id = %s and status in ('queued', 'running') and snapshot_id <> %s
        """,
        [user_id, entry_id, stored["id"]],
    )
    profile = conn.execute("select weights from public.profiles where id = %s", [user_id]).fetchone()
    version = conn.execute("select id from data_versions order by id desc limit 1").fetchone()
    run = enqueue_run(
        conn,
        user_id=user_id,
        entry_id=entry_id,
        snapshot_id=int(stored["id"]),
        # Not "import", which hands back a finished run for this lineup. The plan shown is the newest one.
        trigger="data_refresh",
        weights=profile["weights"] if profile else DEFAULT_WEIGHTS,
        data_version=int(version["id"]) if version else None,
    )
    return int(run["id"])


@router.get("/me")
def get_me(user: dict = Depends(current_user), conn: Connection = Depends(db_conn)) -> dict:
    profile = conn.execute("select * from public.profiles where id = %s", [user["id"]]).fetchone()
    if profile is None:
        raise HTTPException(status_code=404, detail="profile not found")
    snapshot = None
    current = None
    if profile["fpl_entry_id"]:
        snapshot = conn.execute(
            """
            select * from team_snapshots
             where created_by = %s and entry_id = %s
             order by fetched_at desc limit 1
            """,
            [user["id"], profile["fpl_entry_id"]],
        ).fetchone()
        current = get_current_team(conn, user["id"], int(profile["fpl_entry_id"]))
    return {
        "profile": dict(profile),
        "snapshot": dict(snapshot) if snapshot else None,
        "latest_run_id": _latest_run_id(conn, user["id"], profile["fpl_entry_id"]),
        "current_team_saved_at": current.saved_at if current else None,
    }


@router.post("/me/suggested-xi")
@limiter.limit("30/hour", exempt_when=is_super_request)
async def suggested_xi(
    request: Request,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    return await build_suggested_xi(db, settings, user["id"])


@router.post("/me/suggested-transfers")
@limiter.limit("30/hour", exempt_when=is_super_request)
async def suggested_transfers(
    request: Request,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    return await build_suggested_transfers(db, settings, user["id"])


@router.put("/me")
@limiter.limit("30/minute", exempt_when=is_super_request)
def put_me(
    request: Request,
    body: MeUpdate,
    background: BackgroundTasks,
    user: dict = Depends(current_user),
    conn: Connection = Depends(db_conn),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    profile = conn.execute("select * from public.profiles where id = %s", [user["id"]]).fetchone()
    if profile is None:
        raise HTTPException(status_code=404, detail="profile not found")
    weights = body.weights if body.weights is not None else profile["weights"]
    horizon = body.default_horizon if body.default_horizon is not None else profile["default_horizon"]
    max_hits = body.max_hits if body.max_hits is not None else profile["max_hits"]
    conn.execute(
        """
        update public.profiles
           set weights = %s, default_horizon = %s, max_hits = %s
         where id = %s
        """,
        [Json(weights), horizon, max_hits, user["id"]],
    )
    rerun_id = None
    if body.model_fields_set and profile["fpl_entry_id"]:
        snap = conn.execute(
            """
            select id from team_snapshots
             where created_by = %s and entry_id = %s
             order by fetched_at desc limit 1
            """,
            [user["id"], profile["fpl_entry_id"]],
        ).fetchone()
        version = conn.execute("select id from data_versions order by id desc limit 1").fetchone()
        if snap:
            run = enqueue_run(
                conn,
                user_id=user["id"],
                entry_id=int(profile["fpl_entry_id"]),
                snapshot_id=int(snap["id"]),
                trigger="user_rerun",
                weights=weights,
                data_version=int(version["id"]) if version else None,
            )
            rerun_id = int(run["id"])
            background.add_task(kickoff, settings)
    conn.commit()
    return {"ok": True, "run_id": rerun_id}


@router.put("/me/team")
@limiter.limit("30/minute", exempt_when=is_super_request)
async def put_team(
    request: Request,
    body: TeamBody,
    background: BackgroundTasks,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    payload, bootstrap = await fetch_entry_or_404(db, settings, body.entry_id)

    def save(conn: Connection) -> dict:
        snapshot = my_snapshot(conn, user["id"], body.entry_id, payload, bootstrap)
        stored = save_snapshot(conn, snapshot, user["id"])
        conn.execute(
            """
            insert into tracked_entries (user_id, entry_id) values (%s, %s)
            on conflict (user_id, entry_id) do nothing
            """,
            [user["id"], body.entry_id],
        )
        conn.execute(
            """
            update public.profiles
               set fpl_entry_id = %s, fpl_team_name = %s, onboarded_at = coalesce(onboarded_at, now())
             where id = %s
            """,
            [body.entry_id, snapshot.name, user["id"]],
        )
        profile = conn.execute("select weights from public.profiles where id = %s", [user["id"]]).fetchone()
        version = conn.execute("select id from data_versions order by id desc limit 1").fetchone()
        run = enqueue_run(
            conn,
            user_id=user["id"],
            entry_id=body.entry_id,
            snapshot_id=int(stored["id"]),
            trigger="import",
            weights=profile["weights"] if profile else DEFAULT_WEIGHTS,
            data_version=int(version["id"]) if version else None,
        )
        conn.commit()
        return {"snapshot": snapshot.to_payload(), "run_id": int(run["id"]), "status": run["status"]}

    saved = await db.run(save)
    background.add_task(kickoff, settings)
    return saved


@router.get("/me/team")
async def get_team(
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """The team report for the user's own team, with the lineup they saved for the next deadline."""
    entry_id = await db.run(_saved_entry, user["id"])
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)
    return await public_team_with_reason(db, payload, bootstrap, settings, user["id"])


@router.put("/me/team/current")
@limiter.limit("10/minute", exempt_when=is_super_request)
async def put_current_lineup(
    request: Request,
    body: CurrentTeamBody,
    background: BackgroundTasks,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """Save the lineup the user has on FPL for the next deadline, which FPL does not publish."""
    entry_id = await db.run(_saved_entry, user["id"])
    if body.entry_id != entry_id:
        raise HTTPException(
            status_code=409,
            detail=f"That lineup is for team {body.entry_id}. Your saved team is {entry_id}.",
        )
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)
    try:
        check_picks(body.picks, {element.id: element for element in bootstrap.elements})
    except LineupRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    def save(conn: Connection) -> dict:
        team = CurrentTeam(
            season_id=current_season_id(conn),
            for_event=int(payload["entry"]["current_event"]) + 1,
            saved_at=datetime.now(UTC),
            **body.model_dump(),
        )
        if body.source == "manual":
            team = _keep_synced_details(conn, user["id"], team, payload, bootstrap)
        put_current_team(conn, user["id"], team)
        snapshot = my_snapshot(conn, user["id"], entry_id, payload, bootstrap)
        run_id = _save_and_enqueue(conn, user["id"], entry_id, snapshot)
        conn.commit()
        return {"for_event": team.for_event, "run_id": run_id}

    saved = await db.run(save)
    background.add_task(kickoff, settings)
    return saved


def _keep_synced_details(
    conn: Connection, user_id: Any, edited: CurrentTeam, payload: dict[str, Any], bootstrap: BootstrapStatic
) -> CurrentTeam:
    """An edit here moves players around. The squad, and money synced from FPL, stay as they were."""
    before = my_snapshot(conn, user_id, edited.entry_id, payload, bootstrap)
    if {pick.element for pick in edited.picks} != {int(pick["element"]) for pick in before.picks}:
        raise HTTPException(status_code=409, detail="Your squad has changed. Refresh the page and try again.")
    plain = [pick.model_copy(update={"selling_price": None}) for pick in edited.picks]
    kept: dict[str, Any] = {"picks": plain, "bank": None, "free_transfers": None, "active_chip": None}
    synced = get_current_team(conn, user_id, edited.entry_id)
    if synced is not None and synced.applies_to(
        season_id=edited.season_id, entry_id=edited.entry_id, current_event=edited.for_event - 1
    ):
        prices = {pick.element: pick.selling_price for pick in synced.picks}
        kept = {
            "picks": [pick.model_copy(update={"selling_price": prices.get(pick.element)}) for pick in plain],
            "bank": synced.bank,
            "free_transfers": synced.free_transfers,
            "active_chip": synced.active_chip,
        }
    return edited.model_copy(update=kept)


@router.delete("/me/team/current")
@limiter.limit("10/minute", exempt_when=is_super_request)
async def delete_current_lineup(
    request: Request,
    background: BackgroundTasks,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """Go back to the lineup FPL published at the last deadline."""
    entry_id = await db.run(_saved_entry, user["id"])
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)

    def save(conn: Connection) -> dict:
        clear_current_team(conn, user["id"], entry_id)
        snapshot = my_snapshot(conn, user["id"], entry_id, payload, bootstrap)
        run_id = _save_and_enqueue(conn, user["id"], entry_id, snapshot)
        conn.commit()
        return {"run_id": run_id}

    saved = await db.run(save)
    background.add_task(kickoff, settings)
    return saved


@router.post("/me/team/import", status_code=202)
@limiter.limit("30/minute", exempt_when=is_super_request)
async def import_team(
    request: Request,
    body: ImportBody,
    background: BackgroundTasks,
    user: dict = Depends(current_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    entry_id = await db.run(_saved_entry, user["id"])
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)

    def save(conn: Connection) -> dict:
        snapshot = my_snapshot(conn, user["id"], entry_id, payload, bootstrap, body.overrides)
        stored = save_snapshot(conn, snapshot, user["id"])
        overrides = {key: value for key, value in (body.overrides or {}).items() if key != CURRENT_TEAM_KEY}
        if overrides:
            # The saved lineup shares this column and is replaced only by its own routes.
            conn.execute(
                """
                update tracked_entries
                   set overrides = %s::jsonb || case when overrides ? %s
                                              then jsonb_build_object(%s::text, overrides -> %s)
                                              else '{}'::jsonb end
                 where user_id = %s and entry_id = %s
                """,
                [Json(overrides), CURRENT_TEAM_KEY, CURRENT_TEAM_KEY, CURRENT_TEAM_KEY, user["id"], entry_id],
            )
        # Read here and not before the FPL calls, so weights saved meanwhile are the ones queued.
        profile = conn.execute("select weights from public.profiles where id = %s", [user["id"]]).fetchone()
        version = conn.execute("select id from data_versions order by id desc limit 1").fetchone()
        run = enqueue_run(
            conn,
            user_id=user["id"],
            entry_id=entry_id,
            snapshot_id=int(stored["id"]),
            trigger="import",
            weights=profile["weights"] if profile else DEFAULT_WEIGHTS,
            data_version=int(version["id"]) if version else None,
        )
        conn.commit()
        return {"snapshot": snapshot.to_payload(), "run_id": int(run["id"]), "status": run["status"]}

    saved = await db.run(save)
    background.add_task(kickoff, settings)
    return saved


@router.delete("/me")
async def delete_me(
    user: dict = Depends(current_user_short),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    if not settings.supabase_service_role_key:
        raise HTTPException(status_code=500, detail="admin key not configured")
    url = settings.supabase_url.rstrip("/") + f"/auth/v1/admin/users/{user['id']}"
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.delete(
            url,
            headers={
                "Authorization": f"Bearer {settings.supabase_service_role_key}",
                "apikey": settings.supabase_service_role_key,
            },
        )
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail="could not delete auth user")
    return {"ok": True}
