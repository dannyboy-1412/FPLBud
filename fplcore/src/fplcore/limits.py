"""What each kind of account may use. Every plan difference lives here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fplcore.settings import Settings

Plan = Literal["free", "paid", "super"]


@dataclass(frozen=True)
class AccountLimits:
    """None means no limit."""

    plan: Plan
    turns_per_day: int | None
    optimiser_per_hour: int | None
    global_cost_usd: float | None
    daily_cost_usd: float | None
    running_turns: int | None
    turns_per_minute: int | None


def account_limits(settings: Settings, *, super_user: bool, paid: bool) -> AccountLimits:
    if super_user:
        return AccountLimits("super", None, None, None, None, None, None)
    return AccountLimits(
        plan="paid" if paid else "free",
        turns_per_day=settings.chat_paid_turns_per_day if paid else settings.chat_free_turns_per_day,
        optimiser_per_hour=settings.chat_user_optimiser_per_hour,
        global_cost_usd=settings.chat_global_daily_cost_usd,
        daily_cost_usd=settings.chat_paid_daily_cost_usd if paid else settings.chat_free_daily_cost_usd,
        running_turns=settings.chat_paid_running_turns if paid else settings.chat_free_running_turns,
        turns_per_minute=settings.chat_user_turns_per_minute,
    )
