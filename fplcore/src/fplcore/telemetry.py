"""Logs and traces for the API and the ingest jobs, through OpenTelemetry.

Every log line goes to stdout. When OTEL_EXPORTER_OTLP_ENDPOINT is set, logs and traces are also sent
there, and a log line written while serving a request carries that request's trace id.

Never log what a user asked, what they were answered, an email, or a token. Ids are fine.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Sequence
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_ON,
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
)
from opentelemetry.trace import Link, SpanKind, TraceState
from opentelemetry.util.types import Attributes

from fplcore.settings import Settings

log = logging.getLogger("fplbud.telemetry")

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s trace=%(trace_id)s %(message)s"
NO_TRACE = "-"
# These log every request they make at INFO, which the traces already show.
QUIET_LOGGERS = ("httpx", "httpcore", "opentelemetry")
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error")

_providers: list[Any] = []


def current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return trace.format_trace_id(context.trace_id) if context.is_valid else None


class _TraceIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = current_trace_id() or NO_TRACE
        return True


class _DropLoneCalls(Sampler):
    """Drop database and HTTP calls that belong to no request or job.

    The agent worker polls its queue every few seconds, and each poll would be a trace of its own.
    """

    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        if kind is SpanKind.CLIENT:
            return SamplingResult(Decision.DROP)
        return ALWAYS_ON.should_sample(parent_context, trace_id, name, kind, attributes, links, trace_state)

    def get_description(self) -> str:
        return "DropLoneCalls"


def setup_telemetry(service: str, settings: Settings) -> None:
    """Send logs to stdout, and logs and traces to the collector when one is configured."""
    _log_to_stdout()
    if _providers or not settings.otel_exporter_otlp_endpoint:
        return
    # The exporters read the standard variables, which may have come from .env.
    os.environ.setdefault("OTEL_EXPORTER_OTLP_ENDPOINT", settings.otel_exporter_otlp_endpoint)
    if settings.otel_exporter_otlp_headers:
        os.environ.setdefault("OTEL_EXPORTER_OTLP_HEADERS", settings.otel_exporter_otlp_headers)
    _export(service, settings)
    log.info("telemetry on service=%s env=%s release=%s", service, settings.app_env, settings.release)


def flush_telemetry() -> None:
    """Send what is still buffered. Python does this at a normal exit, but not when SIGTERM ends the server."""
    for provider in _providers:
        provider.force_flush(5000)


def _log_to_stdout() -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(getattr(handler, "fplbud", False) for handler in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.fplbud = True  # type: ignore[attr-defined]
        handler.addFilter(_TraceIdFilter())
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    # uvicorn attaches its own handlers, which would keep a server error out of the exported logs.
    for name in UVICORN_LOGGERS:
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    # The API logs one line per request itself, with the trace id and the time taken.
    logging.getLogger("uvicorn.access").disabled = True


def _export(service: str, settings: Settings) -> None:
    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.logging.handler import LoggingHandler
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {
            "service.name": service,
            "service.version": settings.release,
            "deployment.environment.name": settings.app_env,
        }
    )
    tracer_provider = TracerProvider(resource=resource, sampler=ParentBased(root=_DropLoneCalls()))
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    logging.getLogger().addHandler(LoggingHandler(logger_provider=logger_provider))
    _providers.extend([tracer_provider, logger_provider])

    HTTPXClientInstrumentor().instrument()
    # Records the SQL text with its placeholders, never the values.
    PsycopgInstrumentor().instrument()
