import io
from pathlib import Path

import soundfile as sf

from .tts import chunk_text, load_model, synthesize as _synthesize

ASSETS = Path("assets")
_model = None


def get_model():
    global _model
    if _model is None:
        _model = load_model()
    return _model


def render(text: str, voice_id: str) -> bytes:
    """Synthesize *text* with the chosen voice and return a WAV byte string."""
    ref_file = str(ASSETS / f"{voice_id}.wav")
    chunks = chunk_text(text)
    audio, sr = _synthesize(get_model(), ref_file, chunks)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV")
    return buf.getvalue()
