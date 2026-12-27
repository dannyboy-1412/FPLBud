"""What one chat turn has already loaded, so its tools do not read it twice. ToolContext stays plain data."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TurnCache:
    # raw_fields and projections hold the internal ordering numbers. No tool may return them.
    data_version: int | None = None
    season_id: str | None = None
    next_gw: int | None = None
    raw_fields: dict[tuple[str, int, int | None], Any] = field(default_factory=dict)
    projections: dict[tuple[str, int, int | None], tuple[Any, ...]] = field(default_factory=dict)
    lineup: dict[str, Any] | None = None
    lineup_loaded: bool = False
    as_of: str | None = None
    as_of_loaded: bool = False


_current: ContextVar[TurnCache | None] = ContextVar("fplbud_chat_turn_cache", default=None)


def current_cache() -> TurnCache | None:
    return _current.get()


def activate_cache(cache: TurnCache) -> Token[TurnCache | None]:
    return _current.set(cache)


def reset_cache(token: Token[TurnCache | None]) -> None:
    _current.reset(token)
