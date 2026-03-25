import numpy as np
import soundfile as sf
import torch
import torchaudio

# Override torchaudio.load before importing any model code that might call it.
# torchaudio 2.5+ routes loads through torchcodec, which requires FFmpeg shared
# libraries not present in this environment.
def _sf_load(filepath, frame_offset: int = 0, num_frames: int = -1, **_kw):
    data, sr = sf.read(str(filepath), dtype="float32", always_2d=True)
    wav = torch.from_numpy(data.T)  # (channels, samples)
    if frame_offset:
        wav = wav[:, frame_offset:]
    if num_frames > 0:
        wav = wav[:, :num_frames]
    return wav, sr

torchaudio.load = _sf_load

from chatterbox.mtl_tts import ChatterboxMultilingualTTS  # noqa: E402

MAX_CHUNK_CHARS = 150  # keep each chunk as a single model batch


def load_model(device: str | None = None) -> ChatterboxMultilingualTTS:
    if device is None:
        if torch.cuda.is_available():
            device = "cuda"
        elif torch.backends.mps.is_available():
            device = "mps"
        else:
            device = "cpu"
    return ChatterboxMultilingualTTS.from_pretrained(device=device)


def chunk_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split *text* into single-line chunks no longer than *max_chars*.

    Consecutive short lines are joined with a space so each chunk is a single
    model batch. Chunks never contain '\\n'.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    chunks: list[str] = []
    current = ""
    for line in lines:
        if not current:
            current = line
        elif len(current) + 1 + len(line) <= max_chars:
            current = current + " " + line
        else:
            chunks.append(current)
            current = line
    if current:
        chunks.append(current)
    return chunks


def synthesize(
    model: ChatterboxMultilingualTTS,
    ref_file: str,
    chunks: list[str],
    language_id: str = "de",
) -> tuple[np.ndarray, int]:
    """Clone voice from *ref_file* and synthesize *chunks* with 300 ms gaps."""
    sr = model.sr
    silence = np.zeros(int(sr * 0.3), dtype=np.float32)

    segments: list[np.ndarray] = []
    for i, chunk in enumerate(chunks, 1):
        ellipsis = "\u2026" if len(chunk) > 70 else ""
        print(f"[{i}/{len(chunks)}] {chunk[:70]}{ellipsis}")
        wav = model.generate(chunk, language_id=language_id, audio_prompt_path=ref_file)
        segments.append(wav.squeeze().cpu().numpy())

    if not segments:
        return np.array([], dtype=np.float32), sr

    parts: list[np.ndarray] = []
    for i, seg in enumerate(segments):
        if i:
            parts.append(silence)
        parts.append(seg)
    return np.concatenate(parts).astype(np.float32), sr


# ── Worker-process helpers for parallel synthesis ──────────────────────────

_worker_model: ChatterboxMultilingualTTS | None = None
_worker_last_ref: str | None = None  # cached so prepare_conditionals isn't repeated


def _worker_init() -> None:
    """Load the TTS model inside a worker process (called once per worker)."""
    global _worker_model
    print(f"[worker {os.getpid()}] Loading TTS model …", flush=True)
    _worker_model = load_model()
    print(f"[worker {os.getpid()}] Model ready.", flush=True)


def _worker_noop() -> None:
    """No-op submitted at startup to force worker processes to spawn."""


def _worker_generate(args: tuple) -> np.ndarray:
    """Synthesise one chunk in a worker process; returns float32 NumPy array.

    ``args`` is ``(chunk_text, ref_file_path, language_id)``.
    """
    global _worker_last_ref
    chunk, ref_file, language_id = args
    if _worker_model is None:
        raise RuntimeError("Worker model not initialised")
    # Only re-embed the reference audio when it changes between tasks.
    if ref_file != _worker_last_ref:
        _worker_model.prepare_conditionals(ref_file)
        _worker_last_ref = ref_file
    ellipsis = "\u2026" if len(chunk) > 60 else ""
    print(f"[worker {os.getpid()}] {chunk[:60]}{ellipsis}", flush=True)
    wav = _worker_model.generate(chunk, language_id=language_id)  # conds already cached
    return wav.squeeze().cpu().numpy().astype(np.float32)
