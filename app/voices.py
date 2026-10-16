"""Offline catalog of active, attributed voice references."""

import json
import logging
from functools import lru_cache
from pathlib import Path

import soundfile as sf
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
logger = logging.getLogger(__name__)


class Voice(BaseModel):
    id: str
    name: str
    transcript: str
    duration: float
    source_url: str
    source_name: str


@lru_cache(maxsize=1)
def voice_catalog() -> dict[str, Voice]:
    entries = json.loads((ASSETS / "voices.json").read_text(encoding="utf-8"))
    voices = {}
    for entry in entries:
        if not entry.get("active", True):
            continue
        voice_id = entry["id"]
        try:
            info = sf.info(ASSETS / f"{voice_id}.wav")
            transcript = entry["transcript"].strip()
            if not 1 <= info.duration <= 30 or not transcript:
                raise ValueError(
                    "Reference needs 1–30 seconds of audio and a transcript"
                )
            voices[voice_id] = Voice(
                id=voice_id,
                name=entry["name"],
                transcript=transcript,
                duration=round(info.duration, 1),
                source_url=entry["source_url"],
                source_name=entry["source_name"],
            )
        except (KeyError, OSError, ValueError, sf.SoundFileError):
            logger.warning("Skipping unavailable reference %s", voice_id, exc_info=True)
    return voices


def list_voices() -> list[Voice]:
    return sorted(voice_catalog().values(), key=lambda voice: voice.name.casefold())
