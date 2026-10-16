"""Qwen speech generation, pause composition, and complete audio delivery."""

import asyncio
import base64
import logging
import math
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx
import soundfile as sf
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .audio import assemble, encode_audio, process_audio
from .narration import Part, capabilities, plan_text
from .voices import ASSETS, voice_catalog

logger = logging.getLogger(__name__)
AudioFormat = Literal["mp3", "wav", "opus", "aac", "flac", "pcm"]
MEDIA_TYPES = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "pcm": "application/octet-stream",
}
MAX_TEXT = 20_000
GENERATION_TIMEOUT = 20 * 60
Progress = Callable[[str, int, int], None]


class SynthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    voice_id: str
    format: AudioFormat = "mp3"
    speed: float = Field(default=1.0, ge=0.5, le=2.0, allow_inf_nan=False)
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1, strict=True)
    selection_start: int | None = Field(default=None, ge=0, strict=True)
    selection_end: int | None = Field(default=None, ge=1, strict=True)

    @field_validator("text")
    @classmethod
    def nonempty(cls, value: str) -> str:
        # Preserve source positions for selections and error locations.
        if not value.strip():
            raise ValueError("Bitte gesprochenen Text eingeben.")
        return value

    @field_validator("voice_id")
    @classmethod
    def known_voice(cls, value: str) -> str:
        if value not in voice_catalog():
            raise ValueError("Unbekannte oder nicht verfügbare Stimme")
        return value

    @model_validator(mode="after")
    def validate_narration(self):
        self.plan()
        return self

    def plan(self) -> list[Part]:
        if (self.selection_start is None) != (self.selection_end is None):
            raise ValueError("Für die Auswahl werden Anfang und Ende benötigt.")
        selection = (
            (self.selection_start, self.selection_end)
            if self.selection_start is not None
            else None
        )
        return plan_text(self.text, selection)


class SpeechError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def retry_delay(value: str | None, attempt: int) -> float:
    try:
        delay = float(value) if value is not None else 2**attempt
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            delay = (date - datetime.now(UTC)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = 2**attempt
    return max(0, delay) if math.isfinite(delay) else float(2**attempt)


class SpeechService:
    def __init__(
        self, client: httpx.AsyncClient, api_base: str, api_key: str, model: str
    ):
        self.client = client
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.lock = asyncio.Lock()

    def capabilities(self) -> dict:
        return {**capabilities(), "available": bool(self.api_key)}

    def ensure_available(self):
        if not self.api_key:
            raise SpeechError("INFERENCE_API_KEY ist nicht konfiguriert.", 503)

    async def request(
        self,
        body: dict,
        deadline: float,
        progress: Progress,
        completed: int,
        total: int,
    ) -> bytes:
        for attempt in range(5):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            try:
                response = await self.client.post(
                    f"{self.api_base}/audio/speech",
                    json=body,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=httpx.Timeout(
                        min(530, remaining), connect=min(10, remaining)
                    ),
                )
                if response.status_code == 200:
                    return response.content
                if response.status_code in (429, 502, 503, 504):
                    # Retry-After is a lower bound; back off to avoid clients
                    # repeatedly colliding at the same busy GPU slot.
                    delay = max(
                        retry_delay(response.headers.get("Retry-After"), attempt),
                        2**attempt,
                    ) + random.uniform(0.1, 0.5)
                    logger.warning(
                        "Gateway HTTP %s (attempt %s/5)",
                        response.status_code,
                        attempt + 1,
                    )
                elif response.status_code in (401, 403):
                    raise SpeechError(
                        "Der Sprachserver hat den API-Schlüssel abgelehnt."
                    )
                else:
                    logger.error(
                        "Gateway rejected synthesis: HTTP %s", response.status_code
                    )
                    raise SpeechError(
                        "Der Sprachserver konnte diesen Text nicht verarbeiten."
                    )
            except httpx.TransportError as exc:
                logger.warning(
                    "Gateway transport: %s (attempt %s/5)",
                    type(exc).__name__,
                    attempt + 1,
                )
                delay = retry_delay(None, attempt) + random.uniform(0.1, 0.5)
            if attempt == 4:
                break
            progress("retrying", completed, total)
            if delay >= deadline - time.monotonic():
                raise TimeoutError
            await asyncio.sleep(delay)
            progress("generating", completed, total)
        raise SpeechError(
            "Der Sprachserver ist gerade nicht erreichbar. Bitte später erneut versuchen."
        )

    async def synthesize(
        self, request: SynthRequest, progress: Progress | None = None
    ) -> bytes:
        self.ensure_available()
        progress = progress or (lambda *_: None)
        async with self.lock:
            try:
                async with asyncio.timeout(GENERATION_TIMEOUT):
                    deadline = time.monotonic() + GENERATION_TIMEOUT
                    parts = request.plan()
                    reference = base64.b64encode(
                        (ASSETS / f"{request.voice_id}.wav").read_bytes()
                    ).decode()
                    transcript = voice_catalog()[request.voice_id].transcript
                    total = sum(p.is_speech for p in parts)
                    waves = []
                    for part in parts:
                        if not part.is_speech:
                            continue
                        index = len(waves)
                        progress("generating", index, total)
                        body = {
                            "model": self.model,
                            "input": part.text,
                            "reference_audio": f"data:audio/wav;base64,{reference}",
                            "reference_text": transcript,
                            "language": "German",
                            "response_format": "wav",
                            "speed": 1.0,
                        }
                        if request.seed is not None:
                            body["seed"] = (request.seed + index) % 2**32
                        started = time.monotonic()
                        raw = await self.request(body, deadline, progress, index, total)
                        wave = await process_audio(
                            raw,
                            request.speed,
                            deadline - time.monotonic(),
                        )
                        waves.append(wave)
                        logger.info(
                            "section=%s/%s chars=%s generation_seconds=%.3f audio_seconds=%.3f speed=%s",
                            index + 1,
                            total,
                            len(part.text),
                            time.monotonic() - started,
                            len(wave) / 24000,
                            request.speed,
                        )
                        progress("generating", index + 1, total)
                    progress("encoding", total, total)
                    return await encode_audio(
                        assemble(parts, waves),
                        request.format,
                        deadline - time.monotonic(),
                    )
            except TimeoutError as exc:
                raise SpeechError(
                    "Die Aufnahme hat zu lange gedauert. Bitte erneut versuchen.", 504
                ) from exc
            except (OSError, ValueError, sf.SoundFileError) as exc:
                logger.exception("Audio processing failed")
                raise SpeechError(
                    "Die Aufnahme konnte nicht verarbeitet werden. Bitte Stimmenquelle und FFmpeg prüfen."
                ) from exc
