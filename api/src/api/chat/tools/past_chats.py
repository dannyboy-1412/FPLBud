"""Search the user's own earlier chats, the way ChatGPT and Claude refer back to past conversations."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fplcore.chat.guard import without_forecasts
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.db import chat_repo, stats_repo
from fplcore.gameweeks import gameweek_id_at

MAX_CHATS = 5
QUESTION_CHARS = 300
ANSWER_CHARS = 900
_CHIP = re.compile(r"\[\[p:\d+\|([^\]]+)\]\]")


class PastChatArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(default=None, max_length=120)
    days: int | None = Field(default=None, ge=1, le=365)


def _plain(text: str, limit: int) -> str:
    clean = " ".join(_CHIP.sub(r"\1", text).replace("**", "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = PastChatArgs.model_validate(args.model_dump())
    rows = chat_repo.search_past_answers(
        conn,
        ctx.user_id,
        words=re.findall(r"\w+", parsed.query or ""),
        exclude_thread=ctx.thread_id or None,
        days=parsed.days,
        limit=MAX_CHATS,
    )
    gameweeks = stats_repo.current_gameweeks(conn)
    now = ctx.now or datetime.now(UTC)
    found = []
    for row in rows:
        # An answer from before December 2026 may hold a points forecast, which no longer stands.
        answer = without_forecasts(str(row["answer"]))
        if not answer:
            continue
        found.append(
            {
                "chat": row["title"],
                "asked_on": row["asked_at"].date().isoformat(),
                "days_ago": max(0, (now - row["asked_at"]).days),
                "gw": gameweek_id_at(gameweeks, row["asked_at"]),
                "question": _plain(str(row["question"]), QUESTION_CHARS),
                "answer": _plain(answer, ANSWER_CHARS),
            }
        )
    notes = [
        "Earlier advice, true when it was given. Prices, points and fitness in it may be out of date: look them up "
        "again before you quote a figure or repeat the advice.",
    ]
    if not found:
        notes = ["Nothing in the user's other chats matches. Chats are deleted after a while. Say you found nothing."]
    return ToolResult(ok=True, data={"past_chats": found}, notes=notes)


search_past_chats = BoundTool(
    name="search_past_chats",
    description=(
        "Search this user's other chats with you. Use it when they refer to something from before that is not in this "
        "conversation: 'what did you say about Isak last week', 'the plan we made', 'was your captain pick right'. "
        "query is a few key words such as a player's name, or null for the most recent chats. days limits how far back."
    ),
    args_model=PastChatArgs,
    handler=_run,
    long_text_keys=frozenset({"question", "answer", "chat"}),
)
