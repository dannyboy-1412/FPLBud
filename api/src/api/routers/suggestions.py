from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from api.auth import optional_user_short
from api.deps import ShortDb, get_settings_dep, short_db
from api.limiter import is_super_request, limiter
from api.services import fetch_entry_or_404, suggest_plan
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.forecasts import strip_forecasts
from fplcore.settings import Settings

router = APIRouter()


class SuggestionBody(BaseModel):
    entry_id: int
    overrides: dict[str, Any] | None = None
    weights: dict[str, float] | None = None
    horizon: int = Field(default=1, ge=1, le=6)
    max_hits: int | None = Field(default=None, ge=0, le=3)
    lock_ids: list[int] = Field(default_factory=list)
    exclude_ids: list[int] = Field(default_factory=list)


@router.post("/suggestions")
@limiter.limit("10/minute", exempt_when=is_super_request)
async def suggestions(
    request: Request,
    body: SuggestionBody,
    user: dict | None = Depends(optional_user_short),
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    guest = user is None
    horizon = 1 if guest else body.horizon
    weights = dict(DEFAULT_WEIGHTS) if guest else (body.weights or DEFAULT_WEIGHTS)
    payload, bootstrap = await fetch_entry_or_404(db, settings, body.entry_id)
    plan = await suggest_plan(
        db,
        payload,
        bootstrap,
        body.overrides,
        weights=weights,
        horizon=horizon,
        max_hits=None if guest else body.max_hits,
        lock_ids=body.lock_ids,
        exclude_ids=body.exclude_ids,
        user_id=None if user is None else user["id"],
    )
    if plan is None:
        raise HTTPException(status_code=503, detail="metrics not ready")
    return dict(strip_forecasts(plan))
