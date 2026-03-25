from pathlib import Path

import soundfile as sf
from pydantic import BaseModel

ASSETS = Path("assets")


class Voice(BaseModel):
    id: str         # e.g. "ref_01"
    name: str       # e.g. "Voice 1"
    transcript: str # first 100 chars of companion .txt
    duration: float # seconds


def list_voices() -> list[Voice]:
    voices = []
    for wav in sorted(ASSETS.glob("ref_*.wav")):
        vid = wav.stem
        try:
            num = int(vid.removeprefix("ref_"))
            data, sr = sf.read(str(wav))
            duration = round(len(data) / sr, 1)
        except Exception:
            continue
        txt = wav.with_suffix(".txt")
        transcript = txt.read_text(encoding="utf-8").strip()[:100] if txt.exists() else ""
        voices.append(Voice(id=vid, name=f"Voice {num}", transcript=transcript, duration=duration))
    return voices
