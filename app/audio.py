"""Validated 24 kHz audio, recording speed, pauses, and final encoding."""

import asyncio
import io
import logging

import numpy as np
import soundfile as sf

from .narration import Part

logger = logging.getLogger(__name__)
SAMPLE_RATE = 24_000


def read_wav(raw: bytes) -> np.ndarray:
    with sf.SoundFile(io.BytesIO(raw)) as audio:
        if (
            audio.format != "WAV"
            or audio.channels != 1
            or audio.samplerate != SAMPLE_RATE
        ):
            raise ValueError("Der Sprachserver muss Mono-WAV mit 24 kHz liefern.")
        waveform = audio.read(dtype="float32")
    if not len(waveform) or not np.isfinite(waveform).all() or not np.any(waveform):
        raise ValueError("Der Sprachserver hat keine brauchbare Aufnahme geliefert.")
    return waveform


def quiet_samples(waveform: np.ndarray, *, leading=False) -> int:
    frame = SAMPLE_RATE // 200
    edge = waveform[:SAMPLE_RATE] if leading else waveform[-SAMPLE_RATE:][::-1]
    level = float(np.sqrt(np.mean(waveform.astype(np.float64) ** 2)))
    threshold = min(0.003, max(0.0001, level * 0.03))
    count = 0
    for offset in range(0, len(edge) - frame + 1, frame):
        if (
            float(
                np.sqrt(np.mean(edge[offset : offset + frame].astype(np.float64) ** 2))
            )
            >= threshold
        ):
            break
        count += frame
    return count


async def ffmpeg(raw: bytes, arguments: list[str], timeout: float) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-i",
        "pipe:0",
        *arguments,
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, stderr = await asyncio.wait_for(
            process.communicate(raw), timeout=max(0.01, min(180, timeout))
        )
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode or not output:
        logger.error("FFmpeg failed: %s", stderr.decode(errors="replace")[:300])
        raise ValueError("Die Audiobearbeitung ist fehlgeschlagen.")
    return output


async def process_audio(raw: bytes, speed: float, timeout: float) -> np.ndarray:
    waveform = read_wav(raw)
    if speed != 1.0:
        output = await ffmpeg(
            raw,
            ["-af", f"atempo={speed:.8f}", "-c:a", "pcm_f32le", "-f", "wav"],
            timeout,
        )
        waveform = read_wav(output)
    return waveform


def assemble(parts: list[Part], waveforms: list[np.ndarray]) -> bytes:
    joined = []
    previous = None
    speech = iter(waveforms)
    cursor = 0
    for index, part in enumerate(parts):
        data = (
            next(speech)
            if part.is_speech
            else np.zeros(round(SAMPLE_RATE * part.pause_ms / 1000), dtype=np.float32)
        )
        if previous and previous.is_speech:
            # Explicit pauses add their exact length. Natural gaps count toward
            # automatic paragraph/sentence pauses, never trim existing audio.
            existing = quiet_samples(joined[-1]) + (
                quiet_samples(data, leading=True) if part.is_speech else 0
            )
            padding = max(
                0, round(SAMPLE_RATE * previous.gap_after_ms / 1000) - existing
            )
            if padding:
                joined.append(np.zeros(padding, dtype=np.float32))
                cursor += padding
            logger.info(
                "join=%s boundary=%s added_ms=%.1f position_seconds=%.3f",
                index,
                previous.boundary,
                padding * 1000 / SAMPLE_RATE,
                cursor / SAMPLE_RATE,
            )
        joined.append(data)
        cursor += len(data)
        previous = part
    combined = np.concatenate(joined)
    peak = float(np.max(np.abs(combined)))
    if peak > 0.98:
        combined *= 0.98 / peak
    output = io.BytesIO()
    sf.write(output, combined, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return output.getvalue()


async def encode_audio(wav: bytes, output_format: str, timeout: float) -> bytes:
    if output_format == "wav":
        return wav
    options = {
        "mp3": ["-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3"],
        "opus": ["-c:a", "libopus", "-b:a", "64k", "-f", "opus"],
        "aac": ["-c:a", "aac", "-b:a", "96k", "-f", "adts"],
        "flac": ["-c:a", "flac", "-f", "flac"],
        "pcm": ["-ar", "24000", "-c:a", "pcm_s16le", "-f", "s16le"],
    }
    return await ffmpeg(wav, options[output_format], timeout)
