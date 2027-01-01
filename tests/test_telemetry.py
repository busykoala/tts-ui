"""No text, query, visitor's address or exception message leaves with the telemetry."""

import asyncio
import json
import logging
import sys
import unittest

import httpx
from fastapi import FastAPI
from opentelemetry.propagate import set_global_textmap
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry

SECRET = "geheimer-text"


class TelemetryTest(unittest.TestCase):
    def setUp(self):
        set_global_textmap(telemetry.NoPropagation())
        self.kept = InMemorySpanExporter()
        self.provider = TracerProvider(shutdown_on_exit=False)
        self.provider.add_span_processor(
            SimpleSpanProcessor(telemetry.ScrubbingExporter(self.kept))
        )

    def test_a_request_leaves_its_route_and_status_only(self):
        app = FastAPI(
            telemetry=telemetry.fastapi_settings() | {"tracer_provider": self.provider}
        )

        @app.get("/voices/{voice}")
        def voice(voice: str):
            return {}

        @app.get("/healthz")
        def health():
            return {}

        async def ask():
            transport = httpx.ASGITransport(app, client=("192.0.2.7", 1))
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://app",
                headers={"User-Agent": SECRET},
            ) as client:
                await client.get(
                    f"/voices/{SECRET}?token={SECRET}",
                    headers={"traceparent": f"00-{'a' * 32}-{'b' * 16}-01"},
                )
                await client.get("/healthz")

        asyncio.run(ask())
        (span,) = self.kept.get_finished_spans()
        self.assertEqual(span.name, "GET /voices/{voice}")
        self.assertIsNone(span.parent)
        self.assertEqual(span.attributes["http.response.status_code"], 200)
        self.assertNotIn(SECRET, span.to_json())
        self.assertNotIn("192.0.2.7", span.to_json())

    def test_an_exception_leaves_its_type_only(self):
        with self.assertRaises(ValueError):
            with self.provider.get_tracer("test").start_as_current_span("synthesis"):
                raise ValueError(SECRET)
        (span,) = self.kept.get_finished_spans()
        self.assertEqual(
            [dict(event.attributes) for event in span.events],
            [{"exception.type": "ValueError"}],
        )
        self.assertNotIn(SECRET, span.to_json())

    def test_a_trace_is_passed_on_inside_the_cluster_only(self):
        with self.provider.get_tracer("test").start_as_current_span(
            "synthesis"
        ) as span:
            for url, goes in (
                ("http://inference-api.inference.svc.cluster.local:8080/v1", True),
                ("http://inference-api/v1", True),
                ("https://inference.example.org/v1", False),
                ("http://[2001:db8::1]/v1", False),
            ):
                request = httpx.Request("POST", url, headers={"traceparent": "old"})
                asyncio.run(telemetry.propagate(span, request))
                self.assertEqual("traceparent" in request.headers, goes, url)

    def test_a_log_line_holds_no_query_and_no_exception_message(self):
        try:
            raise ValueError(SECRET)
        except ValueError:
            record = logging.LogRecord(
                "app",
                logging.ERROR,
                "",
                0,
                "failed: %s",
                (f"https://example.org/v1?key={SECRET}",),
                sys.exc_info(),
            )
        text = telemetry.JsonLine().format(record)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("\n", text)
        line = json.loads(text)
        self.assertEqual(line["message"], "failed: https://example.org/v1")
        self.assertEqual(line["error"], "ValueError")


if __name__ == "__main__":
    unittest.main()
