from fastapi import APIRouter, Depends

from api.deps import ShortDb, get_settings_dep, short_db
from api.services import fetch_entry_or_404, public_team_with_reason
from fplcore.settings import Settings

router = APIRouter()


@router.get("/public/team/{entry_id}")
async def public_team(
    entry_id: int,
    db: ShortDb = Depends(short_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)
    return await public_team_with_reason(db, payload, bootstrap, settings)
