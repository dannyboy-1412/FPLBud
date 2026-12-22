from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from fplcore.chat.types import ToolResult


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def ok(
    data: dict[str, Any],
    *,
    as_of: str | None,
    data_version: int | None,
    notes: list[str] | None = None,
) -> ToolResult:
    return ToolResult(ok=True, data=data, as_of=as_of, data_version=data_version, notes=list(notes or []))


# Longer than any database tool's own timeout.
QUERY_LIMIT_SECONDS = 25


def limit_queries(conn: Any) -> None:
    """Applies until the transaction ends, so a tool that commits calls it again."""
    conn.execute(f"set local statement_timeout = '{QUERY_LIMIT_SECONDS}s'")
