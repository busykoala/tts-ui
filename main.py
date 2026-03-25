import argparse
from pathlib import Path

import soundfile as sf

from tts import chunk_text, load_model, synthesize


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Convert a text file to German speech using Chatterbox Multilingual.",
    )
    p.add_argument(
        "input",
        nargs="?",
        default="assets/example-story.txt",
        help="Input text file (default: assets/example-story.txt)",
    )
    p.add_argument(
        "--ref-audio",
        required=True,
        metavar="FILE",
        help="Reference audio file whose voice is cloned (a few seconds of German speech)",
    )
    p.add_argument("--output", default="output.wav", metavar="FILE", help="Output WAV file")
    p.add_argument("--language", default="de", metavar="LANG", help="BCP-47 language tag (default: de)")
    return p.parse_args()


def main() -> None:
    args = parse_args()

    text = Path(args.input).read_text(encoding="utf-8").strip()
    chunks = chunk_text(text)
    print(f"Input: {args.input!r}  →  {len(chunks)} chunk(s)")

    model = load_model()
    audio, sr = synthesize(model, args.ref_audio, chunks, language_id=args.language)

    sf.write(args.output, audio, sr)
    print(f"Saved → {args.output}")


if __name__ == "__main__":
    main()
