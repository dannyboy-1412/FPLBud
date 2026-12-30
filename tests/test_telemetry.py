import logging

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBased
from opentelemetry.trace import SpanKind

from api.telemetry import instrument
from fplcore.settings import Settings
from fplcore.telemetry import (
    _DropLoneCalls,
    _TraceIdFilter,
    current_trace_id,
    setup_telemetry,
)


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/teams/{team_id}")
    def team(team_id: int, request: Request) -> dict[str, int]:
        request.state.user_id = "11111111-2222-3333-4444-555555555555"
        return {"team": team_id}

    @app.get("/busy")
    def busy() -> None:
        raise HTTPException(status_code=503, detail="FPLBud is busy")

    @app.get("/crash")
    def crash() -> None:
        raise ValueError("column players.news does not exist")

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    instrument(app)
    return app


async def _get(path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        return await client.get(path)


async def test_a_request_is_logged_by_route_with_the_account(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="fplbud.request")
    await _get("/teams/42")
    [record] = [record for record in caplog.records if record.name == "fplbud.request"]
    assert "method=GET route=/teams/{team_id} status=200" in record.getMessage()
    assert record.user_id == "11111111-2222-3333-4444-555555555555"  # type: ignore[attr-defined]


async def test_a_crash_is_logged_with_its_traceback(caplog: pytest.LogCaptureFixture) -> None:
    response = await _get("/crash")
    assert response.status_code == 500
    [record] = [record for record in caplog.records if record.name == "fplbud.request"]
    assert "route=/crash status=500" in record.getMessage() and record.levelname == "ERROR"
    assert record.exc_info is not None and "players.news" in str(record.exc_info[1])


async def test_a_deliberate_5xx_is_logged_and_still_answered(caplog: pytest.LogCaptureFixture) -> None:
    response = await _get("/busy")
    assert (response.status_code, response.json()) == (503, {"detail": "FPLBud is busy"})
    [record] = [record for record in caplog.records if record.name == "fplbud.request"]
    assert "route=/busy status=503" in record.getMessage() and record.levelname == "ERROR"
    assert record.exc_info is not None and "FPLBud is busy" in str(record.exc_info[1])


async def test_health_checks_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="fplbud.request")
    await _get("/health")
    assert not [record for record in caplog.records if record.name == "fplbud.request"]


def test_only_calls_that_belong_to_a_request_are_traced() -> None:
    tracer = TracerProvider(sampler=ParentBased(root=_DropLoneCalls())).get_tracer("test")
    with tracer.start_as_current_span("queue poll", kind=SpanKind.CLIENT) as alone:
        assert not alone.is_recording()
    with tracer.start_as_current_span("GET /me", kind=SpanKind.SERVER):
        with tracer.start_as_current_span("select", kind=SpanKind.CLIENT) as inside:
            assert inside.is_recording()


def test_log_lines_name_the_trace_they_were_written_in() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", None, None)
    _TraceIdFilter().filter(record)
    assert record.trace_id == "-"  # type: ignore[attr-defined]
    with trace.use_span(TracerProvider().get_tracer("test").start_span("job")):
        _TraceIdFilter().filter(record)
        assert record.trace_id == current_trace_id()  # type: ignore[attr-defined]


def test_nothing_is_exported_without_a_collector() -> None:
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    root.handlers[:] = [handler for handler in before if not getattr(handler, "fplbud", False)]
    kept = list(root.handlers)
    try:
        setup_telemetry("test", Settings(otel_exporter_otlp_endpoint=""))
        added = [handler for handler in root.handlers if handler not in kept]
        assert [type(handler) for handler in added] == [logging.StreamHandler]
    finally:
        root.handlers[:] = before
        root.setLevel(level)
        for name in ("httpx", "httpcore", "opentelemetry"):
            logging.getLogger(name).setLevel(logging.NOTSET)
        logging.getLogger("uvicorn.access").disabled = False
