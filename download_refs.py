#!/usr/bin/env python3
"""Download ~15 German reference speakers from MLS (Multilingual LibriSpeech).

Each segment comes with a human-aligned transcript, so no ASR is needed.
Audio is decoded via soundfile (bypasses torchcodec), then saved as 24 kHz mono WAV
alongside a companion .txt file.

Usage:
    uv run python download_refs.py
    uv run python download_refs.py --count 20 --split train
"""
import argparse
import io
from pathlib import Path

import librosa
import soundfile as sf
from datasets import Audio, load_dataset

ASSETS = Path("assets")
TARGET_SR = 24_000


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--count", type=int, default=15, help="Number of speakers to download (default: 15)")
    p.add_argument("--min-secs", type=float, default=8.0, help="Minimum clip duration in seconds (default: 8)")
    p.add_argument("--max-secs", type=float, default=11.5, help="Maximum clip duration in seconds (default: 11.5)")
    p.add_argument("--min-chars", type=int, default=60, help="Minimum transcript length (default: 60)")
    p.add_argument("--split", default="test", choices=["test", "dev", "train"], help="MLS split to stream (default: test)")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    ASSETS.mkdir(exist_ok=True)

    # Remove old reference files
    removed = sum(1 for p in [*ASSETS.glob("ref_*.wav"), *ASSETS.glob("ref_*.txt")] if p.unlink() is None)
    print(f"Removed {removed} old reference files.")

    print(f"Streaming MLS German ({args.split} split) — looking for {args.count} speakers …")
    ds = load_dataset(
        "facebook/multilingual_librispeech",
        "german",
        split=args.split,
        streaming=True,
    )
    # datasets >=2.21 routes Audio decoding through torchcodec which requires FFmpeg
    # shared libs absent in this environment. decode=False returns raw bytes so we
    # can decode them ourselves with soundfile (pure Python, no FFmpeg needed).
    ds = ds.cast_column("audio", Audio(decode=False))

    seen_speakers: set[int] = set()
    saved = 0

    for sample in ds:
        spk_id: int = sample["speaker_id"]
        text: str = sample["transcript"].strip()

        if spk_id in seen_speakers or len(text) < args.min_chars:
            continue

        audio_bytes: bytes | None = sample["audio"].get("bytes")
        if not audio_bytes:
            continue

        try:
            pcm, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
        except Exception as exc:
            print(f"  [skip] spk={spk_id}: {exc}")
            continue

        audio = pcm[:, 0]  # mono — shape (samples,)
        dur = len(audio) / sr

        if not (args.min_secs <= dur <= args.max_secs):
            continue

        # Resample from 16 kHz (MLS default) to 24 kHz
        if sr != TARGET_SR:
            audio = librosa.resample(audio, orig_sr=sr, target_sr=TARGET_SR)

        seen_speakers.add(spk_id)
        saved += 1
        stem = f"ref_{saved:02d}"

        sf.write(str(ASSETS / f"{stem}.wav"), audio, TARGET_SR, subtype="PCM_16")
        (ASSETS / f"{stem}.txt").write_text(text, encoding="utf-8")

        print(f"  [{saved:2d}/{args.count}] spk={spk_id}  {dur:.1f}s  {text[:65]}")

        if saved >= args.count:
            break

    print(f"\nDone — {saved} reference pairs written to {ASSETS}/")
    if saved < args.count:
        print(f"NOTE: only {saved} speakers matched. Try --split train for more.")


if __name__ == "__main__":
    main()
