"""One log line and one trace per request. The exporters live in fplcore.telemetry."""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.exceptions import HTTPException
from starlette.responses import Response

from fplcore.telemetry import current_trace_id

log = logging.getLogger("fplbud.request")

TRACE_HEADER = b"x-trace-id"
# Render calls this every few seconds.
QUIET_PATHS = {"/health"}


class RequestLog:
    """Plain ASGI, so it does not buffer a stream or get between a stream and its cancellation."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] in QUIET_PATHS:
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 0
        trace_id = current_trace_id()

        async def tagged(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                if trace_id:
                    message = {**message, "headers": [*message["headers"], (TRACE_HEADER, trace_id.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, tagged)
        except Exception:
            # Logged here because uvicorn logs it after the request's trace has ended.
            status = 500
            log.exception("request crashed method=%s route=%s", scope["method"], _route(scope), extra=_who(scope))
            raise
        finally:
            log.log(
                logging.WARNING if status >= 500 else logging.INFO,
                "request method=%s route=%s status=%s ms=%d",
                scope["method"],
                _route(scope),
                status or "dropped",
                (time.perf_counter() - started) * 1000,
                extra=_who(scope),
            )


def _route(scope: Any) -> str:
    """The route's template, so one page's requests group together whatever id is in the URL."""
    route = scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def _who(scope: Any) -> dict[str, str]:
    """The verified account id, which the auth dependency leaves on the request."""
    user_id = scope.get("state", {}).get("user_id")
    return {"user_id": str(user_id)} if user_id else {}


async def log_http_error(request: Request, exc: Exception) -> Response:
    """A 5xx raised on purpose is still a fault, and its cause is only known here."""
    assert isinstance(exc, HTTPException)
    if exc.status_code >= 500:
        log.error("request failed status=%s detail=%s", exc.status_code, exc.detail, exc_info=exc)
    return await http_exception_handler(request, exc)


def note_user(user_id: object) -> None:
    """Tie the current trace to an account id, never to a name or an email."""
    if user_id:
        trace.get_current_span().set_attribute("user.id", str(user_id))


def instrument(app: FastAPI) -> None:
    app.add_middleware(RequestLog)
    app.add_exception_handler(HTTPException, log_http_error)
    # A streamed answer would otherwise add a span for every chunk it sends.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="/health$", exclude_spans=["receive", "send"])
