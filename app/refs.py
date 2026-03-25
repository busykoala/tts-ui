"""Download German reference speakers from MLS (Multilingual LibriSpeech)."""
import io
from pathlib import Path

import librosa
import soundfile as sf
from datasets import Audio, load_dataset

ASSETS = Path("assets")
TARGET_SR = 24_000
COUNT = 30
MIN_SECS = 8.0
MAX_SECS = 11.5
MIN_CHARS = 60
SPLIT = "test"


def clean_refs() -> None:
    """Remove all existing ref_*.wav / ref_*.txt files from assets/."""
    removed = sum(
        1 for p in [*ASSETS.glob("ref_*.wav"), *ASSETS.glob("ref_*.txt")]
        if p.unlink() is None
    )
    if removed:
        print(f"Removed {removed} old reference files.")


def download_refs(
    count: int = COUNT,
    min_secs: float = MIN_SECS,
    max_secs: float = MAX_SECS,
    min_chars: int = MIN_CHARS,
    split: str = SPLIT,
) -> int:
    """Download *count* unique German speakers; returns number actually saved."""
    ASSETS.mkdir(exist_ok=True)
    clean_refs()

    print(f"Streaming MLS German ({split} split) — looking for {count} speakers …")
    ds = load_dataset(
        "facebook/multilingual_librispeech",
        "german",
        split=split,
        streaming=True,
    )
    # decode=False returns raw bytes so we can decode with soundfile (no FFmpeg needed)
    ds = ds.cast_column("audio", Audio(decode=False))

    seen_speakers: set[int] = set()
    saved = 0

    for sample in ds:
        spk_id: int = sample["speaker_id"]
        text: str = sample["transcript"].strip()

        if spk_id in seen_speakers or len(text) < min_chars:
            continue

        audio_bytes: bytes | None = sample["audio"].get("bytes")
        if not audio_bytes:
            continue

        try:
            pcm, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
        except Exception as exc:
            print(f"  [skip] spk={spk_id}: {exc}")
            continue

        audio = pcm[:, 0]  # mono
        dur = len(audio) / sr

        if not (min_secs <= dur <= max_secs):
            continue

        if sr != TARGET_SR:
            audio = librosa.resample(audio, orig_sr=sr, target_sr=TARGET_SR)

        seen_speakers.add(spk_id)
        saved += 1
        stem = f"ref_{saved:02d}"

        sf.write(str(ASSETS / f"{stem}.wav"), audio, TARGET_SR, subtype="PCM_16")
        (ASSETS / f"{stem}.txt").write_text(text, encoding="utf-8")

        print(f"  [{saved:2d}/{count}] spk={spk_id}  {dur:.1f}s  {text[:65]}")

        if saved >= count:
            break

    print(f"Done — {saved} reference pairs written to {ASSETS}/")
    if saved < count:
        print(f"NOTE: only {saved} speakers matched. Try split='train' for more.")

    return saved
