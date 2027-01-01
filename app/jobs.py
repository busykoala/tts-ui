"""One worker, a removable waiting queue, and ephemeral complete recordings."""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from opentelemetry import trace

from . import telemetry
from .speech import SpeechError, SpeechService, SynthRequest

logger = logging.getLogger(__name__)
RETENTION_SECONDS = 3600


@dataclass
class SynthesisJob:
    id: str
    request: SynthRequest | None
    format: str
    total_chunks: int
    origin: trace.SpanContext  # the request that queued it
    state: str = "queued"
    completed_chunks: int = 0
    error: str | None = None
    finished_at: float | None = None
    path: Path | None = None

    def update_progress(self, state: str, completed: int, total: int):
        self.state, self.completed_chunks, self.total_chunks = state, completed, total

    def status(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "completed_chunks": self.completed_chunks,
            "total_chunks": self.total_chunks,
            "error": self.error,
            "status_url": f"/api/syntheses/{self.id}",
            "audio_url": f"/api/syntheses/{self.id}/audio"
            if self.state == "completed"
            else None,
        }


class JobManager:
    def __init__(self, speech: SpeechService):
        self.speech = speech
        self.jobs: dict[str, SynthesisJob] = {}
        self.queue: deque[SynthesisJob] = deque()
        self.ready = asyncio.Event()
        self.storage = TemporaryDirectory(prefix="qwen-audio-")
        self.worker = None
        self.cleaner = None
        self.active: SynthesisJob | None = None
        self.active_task = None
        self.closing = False

    def start(self):
        self.worker = asyncio.create_task(self.run(), name="speech-worker")
        self.cleaner = asyncio.create_task(
            self.clean_periodically(), name="speech-cleanup"
        )

    def prune(self):
        now = time.monotonic()
        for job_id, job in list(self.jobs.items()):
            if (
                job.finished_at is not None
                and now - job.finished_at >= RETENTION_SECONDS
            ):
                if job.path:
                    job.path.unlink(missing_ok=True)
                del self.jobs[job_id]

    def submit(self, request: SynthRequest) -> SynthesisJob:
        self.speech.ensure_available()
        self.prune()
        if len(self.queue) >= 8:
            raise SpeechError(
                "Die Warteschlange ist voll. Bitte später erneut versuchen.", 503
            )
        job = SynthesisJob(
            uuid4().hex,
            request,
            request.format,
            sum(p.is_speech for p in request.plan()),
            trace.get_current_span().get_span_context(),
        )
        self.jobs[job.id] = job
        self.queue.append(job)
        self.ready.set()
        return job

    def get(self, job_id: str) -> SynthesisJob | None:
        self.prune()
        return self.jobs.get(job_id)

    async def cancel(self, job: SynthesisJob):
        if job.state in {"completed", "failed", "cancelled"}:
            return
        if job is self.active:
            task = self.active_task
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        else:
            self.queue.remove(job)
        if job.path:
            job.path.unlink(missing_ok=True)
            job.path = None
        job.state, job.request, job.finished_at = "cancelled", None, time.monotonic()

    async def run(self):
        while True:
            await self.ready.wait()
            while self.queue:
                job = self.queue.popleft()
                self.active = job
                path = Path(self.storage.name) / f"{job.id}.{job.format}"
                # Linked, not below it: the request has ended long ago.
                span = telemetry.tracer.start_span(
                    "synthesis",
                    links=[trace.Link(job.origin)],
                    attributes={"synthesis.sections": job.total_chunks},
                )
                with trace.use_span(span):
                    self.active_task = asyncio.create_task(
                        self.speech.synthesize(job.request, job.update_progress)
                    )
                try:
                    audio = await self.active_task
                    path.write_bytes(audio)
                    job.path, job.state = path, "completed"
                except asyncio.CancelledError:
                    job.state = "cancelled"
                    if self.closing or asyncio.current_task().cancelling():
                        raise
                except SpeechError as exc:
                    job.state, job.error = "failed", str(exc)
                except Exception:
                    with trace.use_span(span):
                        logger.exception("Synthesis job %s failed", job.id)
                    job.state, job.error = (
                        "failed",
                        "Die Aufnahme konnte nicht erstellt werden. Bitte erneut versuchen.",
                    )
                finally:
                    if job.state != "completed":
                        path.unlink(missing_ok=True)
                    job.finished_at, job.request = time.monotonic(), None
                    span.set_attribute("synthesis.outcome", job.state)
                    if job.state == "failed":
                        span.set_status(trace.StatusCode.ERROR)
                    span.end()
                    self.active, self.active_task = None, None
            self.ready.clear()

    async def clean_periodically(self):
        while True:
            await asyncio.sleep(60)
            self.prune()

    async def close(self):
        self.closing = True
        tasks = [task for task in (self.worker, self.cleaner) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.queue.clear()
        self.storage.cleanup()
        self.jobs.clear()
