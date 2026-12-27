"""Chat threads and the SSE send endpoint. A turn's connection is closed before the stream starts."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from api.chat.auth_dep import chat_user
from api.chat.history import charts_from
from api.chat.runtime import ChatRuntime, Prepared, Refuse, unanswered
from api.chat.sse import frames
from api.limiter import is_super_request, limiter
from fplcore.chat.events import Chart
from fplcore.db import chat_repo, stats_repo
from fplcore.gameweeks import gameweek_id_at

router = APIRouter()


class ThreadBody(BaseModel):
    title: str | None = Field(default=None, max_length=80)


class SendBody(BaseModel):
    text: str
    client_msg_id: str | None = Field(default=None, max_length=80)


class StopBody(BaseModel):
    client_msg_id: str | None = Field(default=None, max_length=80)
    turn_id: int | None = None


class FeedbackBody(BaseModel):
    value: Literal[-1, 1]
    reason: str | None = Field(default=None, max_length=200)


class MemoryDecision(BaseModel):
    proposal_id: int
    accept: bool = True


def _runtime(request: Request) -> ChatRuntime:
    runtime = getattr(request.app.state, "chat_runtime", None)
    if not isinstance(runtime, ChatRuntime):
        raise HTTPException(status_code=503, detail={"code": "CHAT_DISABLED", "message": "Chat is turned off."})
    return runtime


def _user_id(user: dict[str, Any]) -> str:
    return str(user["id"])


def _is_super(user: dict[str, Any]) -> bool:
    return bool(user.get("super_user"))


def _thread_id(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Thread not found.") from exc


def _refuse(refuse: Refuse) -> HTTPException:
    detail: dict[str, Any] = {"code": refuse.code, "message": refuse.message}
    if refuse.turns_left is not None:
        detail["turns_left_today"] = refuse.turns_left
    if refuse.retryable:
        detail["retryable"] = True
    return HTTPException(status_code=refuse.status_code, detail=detail)


def _enabled(runtime: ChatRuntime, user_id: str) -> None:
    if runtime.enabled_for(user_id):
        return
    raise HTTPException(status_code=503, detail={"code": "CHAT_DISABLED", "message": "Chat is turned off."})


@router.get("/chat/health")
def chat_health(request: Request, user: dict[str, Any] = Depends(chat_user)) -> dict[str, Any]:
    runtime = getattr(request.app.state, "chat_runtime", None)
    enabled = bool(runtime and runtime.enabled_for(_user_id(user)))
    return {"enabled": enabled}


@router.post("/chat/threads")
def create_thread(
    request: Request,
    body: ThreadBody | None = None,
    user: dict[str, Any] = Depends(chat_user),
) -> dict[str, Any]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    title = body.title if body else None
    with runtime.open_conn() as conn:
        row = chat_repo.create_thread(conn, user_id, title)
    return {"id": str(row["id"]), "title": row["title"]}


@router.get("/chat/threads")
def list_threads(request: Request, user: dict[str, Any] = Depends(chat_user)) -> dict[str, Any]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        rows = chat_repo.list_threads(conn, user_id)
        gameweeks = stats_repo.current_gameweeks(conn)
    return {
        "gameweek": gameweek_id_at(gameweeks, datetime.now(UTC)),
        "threads": [
            {**_thread(row), "gameweek": gameweek_id_at(gameweeks, row["updated_at"])} for row in rows
        ],
    }


@router.get("/chat/threads/{thread_id}")
def get_thread(request: Request, thread_id: str, user: dict[str, Any] = Depends(chat_user)) -> dict[str, Any]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        thread = chat_repo.get_thread(conn, _thread_id(thread_id), user_id)
        if thread is None:
            raise HTTPException(status_code=404, detail="Thread not found.")
        # The turn first: if it ends in between, its answer is in the messages.
        turn = chat_repo.latest_turn(conn, str(thread["id"]))
        messages = chat_repo.visible_messages(conn, str(thread["id"]))
        chart_rows = chat_repo.chart_results(conn, str(thread["id"]))
    drawn: dict[int, list[str]] = {}
    for row in chart_rows:
        drawn.setdefault(int(row["turn_id"]), []).append(str(row["content"]))
    charts = {turn_id: charts_from(contents) for turn_id, contents in drawn.items()}
    running = turn is not None and turn["status"] == "running"
    # A question left at the end with nothing after it needs an explanation.
    open_ended = turn is not None and bool(messages) and messages[-1]["role"] == "user"
    return {
        "thread": _thread(thread),
        "messages": [_message(row, charts.get(row["turn_id"], [])) for row in messages],
        "running_turn": int(turn["id"]) if running and open_ended else None,
        "unanswered": unanswered(turn) if open_ended and not running else None,
    }


@router.delete("/chat/threads/{thread_id}")
async def delete_thread(request: Request, thread_id: str, user: dict[str, Any] = Depends(chat_user)) -> Response:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    wanted = _thread_id(thread_id)
    await runtime.stop(user_id, thread_id=wanted)

    def delete() -> bool:
        with runtime.open_conn() as conn:
            return chat_repo.delete_thread(conn, wanted, user_id)

    found = await run_in_threadpool(delete)
    if not found:
        raise HTTPException(status_code=404, detail="Thread not found.")
    return Response(status_code=204)


@router.delete("/chat/threads")
async def delete_all_threads(request: Request, user: dict[str, Any] = Depends(chat_user)) -> dict[str, int]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    await runtime.stop(user_id)

    def delete() -> int:
        with runtime.open_conn() as conn:
            return chat_repo.delete_all_threads(conn, user_id)

    return {"deleted": await run_in_threadpool(delete)}


@router.post("/chat/threads/{thread_id}/messages")
# The real limit (CHAT_USER_TURNS_PER_MINUTE) is counted in the database, across servers. This one only
# keeps a flood of refused requests off the database.
@limiter.limit("20/minute", exempt_when=is_super_request)
async def send_message(
    request: Request,
    thread_id: str,
    body: SendBody,
    user: dict[str, Any] = Depends(chat_user),
    x_fplbud_client: str | None = Header(default=None, alias="X-FPLBud-Client"),
    x_fplbud_background: str | None = Header(default=None, alias="X-FPLBud-Background"),
) -> StreamingResponse:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    prepared = await runtime.prepare(
        user_id=user_id,
        thread_id=_thread_id(thread_id),
        text=body.text,
        client_msg_id=body.client_msg_id,
        client=x_fplbud_client,
        super_user=_is_super(user),
    )
    if isinstance(prepared, Refuse):
        raise _refuse(prepared)
    # A client that asks for this can leave and come back, and has to call /chat/stop to stop an answer.
    # For one that does not, such as the terminal app, dropping the connection is how it stops.
    if x_fplbud_background == "1":
        return _sse(runtime.start(prepared, body.client_msg_id))
    return ChatStream(runtime, prepared)


@router.get("/chat/turns/{turn_id}/stream")
async def follow_turn(request: Request, turn_id: int, user: dict[str, Any] = Depends(chat_user)) -> StreamingResponse:
    """An answer from its start: live while it runs, then as saved."""
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    events = await runtime.follow(turn_id, user_id, super_user=_is_super(user))
    if events is None:
        raise HTTPException(status_code=404, detail="Answer not found.")
    return _sse(events)


@router.post("/chat/stop")
async def stop_answer(request: Request, body: StopBody, user: dict[str, Any] = Depends(chat_user)) -> dict[str, bool]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    if body.turn_id is None and not body.client_msg_id:
        raise HTTPException(status_code=422, detail="Say which answer to stop.")
    return {"stopped": await runtime.stop(user_id, turn_id=body.turn_id, client_msg_id=body.client_msg_id or None)}


@router.post("/chat/messages/{message_id}/feedback")
def feedback(
    request: Request,
    message_id: int,
    body: FeedbackBody,
    user: dict[str, Any] = Depends(chat_user),
) -> dict[str, bool]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        saved = chat_repo.set_feedback(conn, message_id, user_id, body.value, body.reason)
    if not saved:
        raise HTTPException(status_code=404, detail="Message not found.")
    return {"ok": True}


@router.get("/chat/usage")
def usage(request: Request, user: dict[str, Any] = Depends(chat_user)) -> dict[str, Any]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        today = chat_repo.usage_today(conn, user_id)
        limits = runtime.limits_for(conn, user_id, super_user=_is_super(user))
    cap = limits.turns_per_day
    used = int(today["turns"])
    broke = limits.daily_cost_usd is not None and today["cost_usd"] >= limits.daily_cost_usd
    # A null cap and null turns_left mean no daily limit.
    return {
        "plan": limits.plan,
        "turns_used": used,
        "turns_left": None if cap is None else 0 if broke else max(0, cap - used),
        "daily_cap": cap,
        "resets_at": "00:00 UTC",
    }


@router.get("/chat/memory")
def list_memory(request: Request, user: dict[str, Any] = Depends(chat_user)) -> dict[str, Any]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        rows = chat_repo.list_memory(conn, user_id)
    return {"memory": [{"key": row["key"], "value": row["value"]} for row in rows]}


@router.post("/chat/memory/confirm")
def confirm_memory(
    request: Request,
    body: MemoryDecision,
    user: dict[str, Any] = Depends(chat_user),
) -> dict[str, Any]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        if body.accept:
            saved = chat_repo.confirm_proposal(conn, body.proposal_id, user_id)
            if saved is None:
                raise HTTPException(status_code=404, detail="That preference expired.")
            return {"ok": True, **saved}
        dismissed = chat_repo.dismiss_proposal(conn, body.proposal_id, user_id)
    if not dismissed:
        raise HTTPException(status_code=404, detail="That preference expired.")
    return {"ok": True}


@router.delete("/chat/memory")
def delete_memory(
    request: Request,
    user: dict[str, Any] = Depends(chat_user),
    key: str | None = None,
) -> dict[str, int]:
    runtime = _runtime(request)
    user_id = _user_id(user)
    _enabled(runtime, user_id)
    with runtime.open_conn() as conn:
        if key:
            deleted = 1 if chat_repo.delete_memory(conn, user_id, key) else 0
        else:
            deleted = chat_repo.delete_all_memory(conn, user_id)
    return {"deleted": deleted}


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _sse(events: AsyncIterator[BaseModel]) -> StreamingResponse:
    return StreamingResponse(frames(events), media_type="text/event-stream", headers=SSE_HEADERS)


class ChatStream(StreamingResponse):
    """One turn as SSE. If the reader left before the first event, the turn is still closed."""

    def __init__(self, runtime: ChatRuntime, prepared: Prepared) -> None:
        super().__init__(
            frames(runtime.events(prepared)),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
        self._runtime = runtime
        self._prepared = prepared

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._runtime.close_unread(self._prepared)


def _thread(row: dict[str, Any]) -> dict[str, Any]:
    updated = row.get("updated_at")
    return {
        "id": str(row["id"]),
        "title": row.get("title"),
        "message_count": row.get("message_count", 0),
        "updated_at": updated.isoformat() if isinstance(updated, datetime) else updated,
    }


def _message(row: dict[str, Any], charts: list[Chart]) -> dict[str, Any]:
    created = row.get("created_at")
    return {
        "id": int(row["id"]),
        "role": row["role"],
        "content": row["content"],
        "citations": row.get("citations") or [],
        "charts": [chart.model_dump(mode="json") for chart in charts] if row["role"] == "assistant" else [],
        "feedback": row.get("feedback"),
        "created_at": created.isoformat() if isinstance(created, datetime) else created,
    }
