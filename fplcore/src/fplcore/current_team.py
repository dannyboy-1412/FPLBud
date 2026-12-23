"""The lineup a manager has right now, for a deadline that has not passed yet.

FPL publishes picks only once a deadline passes, so the public squad is always last week's. The
manager sends the current one from their own FPL page, or edits it here. It is used until its
gameweek's picks are published, and then the public squad takes over again.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from fplcore.constants import MAX_FREE_TRANSFERS
from fplcore.models import Pick, PicksPayload

# The key inside tracked_entries.overrides and team_snapshots.overrides.
CURRENT_TEAM_KEY = "current_team"


class CurrentPick(BaseModel):
    element: int = Field(gt=0)
    position: int = Field(ge=1, le=15)
    is_captain: bool = False
    is_vice_captain: bool = False
    selling_price: int | None = Field(default=None, ge=0, le=1000)


class CurrentTeam(BaseModel):
    season_id: str
    entry_id: int
    for_event: int
    source: Literal["fpl", "manual"]
    saved_at: datetime
    picks: list[CurrentPick] = Field(min_length=15, max_length=15)
    # None when the manager only edited the lineup, so the public estimate stands.
    bank: int | None = Field(default=None, ge=0, le=10_000)
    free_transfers: int | None = Field(default=None, ge=0, le=MAX_FREE_TRANSFERS)
    active_chip: Literal["wildcard", "freehit", "bboost", "3xc"] | None = None

    def applies_to(self, *, season_id: str, entry_id: int, current_event: int) -> bool:
        """False once the gameweek it was saved for has published picks."""
        return (
            self.season_id == season_id
            and self.entry_id == entry_id
            and self.for_event == current_event + 1
        )

    def marker(self) -> dict[str, Any]:
        """What a snapshot keeps about its origin. No time, so saving the same lineup twice hashes the same."""
        return {"for_event": self.for_event, "source": self.source}

    def published_shape(self, published: PicksPayload) -> PicksPayload:
        """These picks in the shape FPL publishes, so everything derived from picks follows them."""
        chip = self.active_chip
        picks = [
            Pick(
                element=pick.element,
                position=pick.position,
                multiplier=_multiplier(pick, chip),
                is_captain=pick.is_captain,
                is_vice_captain=pick.is_vice_captain,
            )
            for pick in sorted(self.picks, key=lambda item: item.position)
        ]
        return published.model_copy(update={"picks": picks, "active_chip": chip, "automatic_subs": []})


def _multiplier(pick: CurrentPick, chip: str | None) -> int:
    if pick.is_captain:
        return 3 if chip == "3xc" else 2
    return 1 if pick.position <= 11 or chip == "bboost" else 0


def stored_current_team(overrides: object) -> CurrentTeam | None:
    raw = overrides.get(CURRENT_TEAM_KEY) if isinstance(overrides, dict) else None
    if raw is None:
        return None
    try:
        return CurrentTeam.model_validate(raw)
    except ValidationError:
        return None
