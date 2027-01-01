"""Traces over OTLP/HTTP and JSON log lines on stdout, for the cluster.

Without OTEL_EXPORTER_OTLP_ENDPOINT everything here does nothing. What leaves the
process is a list of what may, not of what may not: route templates instead of
addresses, the host alone of an outgoing call, the type of an exception without its
message, which can repeat the text to be spoken.
"""

import json
import logging
import os
import re
import sys
import threading
import traceback
from datetime import UTC, datetime

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.propagate import set_global_textmap
from opentelemetry.propagators.textmap import TextMapPropagator
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

KEPT = {
    "http.request.method",
    "http.response.status_code",
    "http.route",
    "server.address",
    "server.port",
    "error.type",
    "synthesis.sections",
    "synthesis.outcome",
}
EXPORT_SECONDS = 5  # one batch, retries included
FLUSH_SECONDS = 3  # how long the end of the process waits for the collector
QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
PROBES = {"/healthz", "/readyz"}
TRACE_CONTEXT = TraceContextTextMapPropagator()
ENABLED = bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"))
# Without a processor nothing is exported; `start` adds it. Named explicitly: the
# default detectors would add more of the environment. At exit the provider itself
# would wait 30 seconds for a collector that is down; `flush` does not.
PROVIDER = (
    TracerProvider(
        resource=Resource({"service.name": os.getenv("OTEL_SERVICE_NAME", "tts-ui")}),
        shutdown_on_exit=False,
    )
    if ENABLED
    else trace.NoOpTracerProvider()
)
tracer = PROVIDER.get_tracer("tts-ui")


def scrub(span: ReadableSpan) -> ReadableSpan:
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes={k: v for k, v in span.attributes.items() if k in KEPT},
        events=[
            Event(
                event.name,
                {"exception.type": event.attributes.get("exception.type", "")},
                event.timestamp,
            )
            for event in span.events
            if event.name == "exception"
        ],
        links=[trace.Link(link.context) for link in span.links],
        kind=span.kind,
        # The description repeats the exception's message.
        status=trace.Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class ScrubbingExporter(SpanExporter):
    def __init__(self, exporter: SpanExporter):
        self.exporter = exporter

    def export(self, spans) -> SpanExportResult:
        return self.exporter.export([scrub(span) for span in spans])

    def shutdown(self):
        self.exporter.shutdown()


def internal(host: str) -> bool:
    """Whether a host lies inside the cluster: only there may a traceparent go."""
    return ":" not in host and (
        "." not in host or host.endswith((".svc", ".cluster.local"))
    )


class NoPropagation(TextMapPropagator):
    """No library passes a trace on by itself, nor takes one from a visitor."""

    fields = frozenset()

    def extract(self, carrier, context=None, getter=None):
        return context or Context()

    def inject(self, carrier, context=None, setter=None):
        pass


async def propagate(_span, request):
    # A redirect brings the headers of the request before.
    request.headers.pop("traceparent", None)
    if internal(request.url.host):
        TRACE_CONTEXT.inject(request.headers)


class JsonLine(logging.Formatter):
    """One line per entry; of an exception only its type and where it passed."""

    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": QUERY.sub(r"\1", record.getMessage()),
        }
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            line["trace_id"] = trace.format_trace_id(span.trace_id)
            line["span_id"] = trace.format_span_id(span.span_id)
        if record.exc_info and record.exc_info[1]:
            error = record.exc_info[1]
            line["error"] = type(error).__name__
            line["stack"] = [
                f"{frame.f_code.co_filename}:{number} {frame.f_code.co_name}"
                for frame, number in traceback.walk_tb(error.__traceback__)
            ]
        return json.dumps(line, ensure_ascii=False)


def start():
    if not ENABLED:
        return
    set_global_textmap(NoPropagation())
    PROVIDER.add_span_processor(
        BatchSpanProcessor(ScrubbingExporter(OTLPSpanExporter(timeout=EXPORT_SECONDS)))
    )
    # The same attribute names as FastAPI's own spans.
    os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http")
    HTTPXClientInstrumentor().instrument(
        tracer_provider=PROVIDER, async_request_hook=propagate
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLine())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # A collector that is down: one line per lost batch, not one per attempt and span.
    logging.getLogger("opentelemetry").setLevel(logging.ERROR)
    # uvicorn has set up its own text lines before it imports the app.
    server = logging.getLogger("uvicorn")
    server.handlers, server.propagate = [], True


def fastapi_settings() -> dict:
    return {
        "tracer_provider": PROVIDER,
        "metrics": False,
        "logs": False,  # would hold exception messages and stack traces
        "operation_spans": False,
        "auto_configure": False,  # would export past the scrubbing
        "exclude": lambda scope: scope["path"] in PROBES,
    }


def flush():
    """Send what is waiting, for FLUSH_SECONDS at most."""
    if ENABLED:
        sender = threading.Thread(target=PROVIDER.force_flush, daemon=True)
        sender.start()
        sender.join(FLUSH_SECONDS)
