"""Plan spoken paragraphs and explicit pauses; Qwen receives plain text only."""

import re
from dataclasses import dataclass

MAX_UTTERANCE = 900
MAX_PARTS = 500


class AnnotationError(ValueError):
    def __init__(self, text: str, position: int, message: str):
        line = text.count("\n", 0, position) + 1
        column = position - text.rfind("\n", 0, position)
        super().__init__(f"Zeile {line}, Spalte {column}: {message}")


@dataclass
class Part:
    text: str = ""
    pause_ms: int = 0
    gap_after_ms: int = 0
    boundary: str = "continuation"

    @property
    def is_speech(self) -> bool:
        return bool(self.text)


def split_sentences(text: str, limit: int = MAX_UTTERANCE) -> list[str]:
    chunks = []
    remaining = text.strip()
    while len(remaining) > limit:
        window = remaining[: limit + 1]
        ends = [
            m.end()
            for m in re.finditer(r"[.!?…]+[»”’“\"')\]]*(?=\s|$)\s*", window)
            if m.end() <= limit
        ]
        cut = (
            ends[-1]
            if ends
            else max(window.rfind(" ", 0, limit + 1), window.rfind("\n", 0, limit + 1))
        )
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def plan_text(text: str, selection: tuple[int, int] | None = None) -> list[Part]:
    """Validate pauses in the whole source, optionally rendering a selected range.

    Positions are Unicode code points, including CR/LF in the source.
    Blank lines separate paragraphs; a single newline stays within its paragraph.
    """
    start, end = selection if selection is not None else (0, len(text))
    if not 0 <= start < end <= len(text):
        raise ValueError("Bitte einen gültigen Textbereich markieren.")
    parts = []
    groups = []
    paragraph_start = 0
    boundaries = list(re.finditer(r"(?:\r?\n)[ \t]*(?:\r?\n)(?:[ \t]*\r?\n)*", text))
    for paragraph_end, next_start in [(m.start(), m.end()) for m in boundaries] + [
        (len(text), len(text))
    ]:
        fragments = []
        group_start = len(parts)

        def flush():
            value = "".join(fragments)
            fragments.clear()
            chunks = split_sentences(value)
            for index, chunk in enumerate(chunks):
                gap = 350 if index < len(chunks) - 1 else 0
                boundary = "sentence" if gap else "continuation"
                parts.append(Part(chunk, gap_after_ms=gap, boundary=boundary))

        i = paragraph_start
        while i < paragraph_end:
            ch = text[i]
            if ch == "\\" and i + 1 < paragraph_end and text[i + 1] in "[]":
                if start <= i < end or start <= i + 1 < end:
                    fragments.append(text[i + 1])
                i += 2
                continue
            if ch == "[":
                close = text.find("]", i + 1, paragraph_end)
                if (
                    close < 0
                    or "[" in text[i + 1 : close]
                    or "\n" in text[i + 1 : close]
                ):
                    raise AnnotationError(
                        text, i, "Die Anweisung ist nicht richtig geschlossen."
                    )
                tag = text[i + 1 : close].strip().lower()
                if selection and (i < start <= close or i < end <= close):
                    raise AnnotationError(
                        text,
                        i,
                        "Die Markierung darf eine Anweisung nicht zerschneiden.",
                    )
                if pause := re.fullmatch(r"pause:(\d{1,4})ms", tag):
                    duration = int(pause[1])
                    if not 1 <= duration <= 3000:
                        raise AnnotationError(
                            text, i, "Eine Pause muss zwischen 1 und 3.000 ms dauern."
                        )
                    if start <= i and close < end:
                        flush()
                        parts.append(Part(pause_ms=duration, boundary="explicit"))
                else:
                    raise AnnotationError(
                        text,
                        i,
                        f"Die Anweisung [{tag}] wird nicht unterstützt. "
                        "Bitte entfernen; erlaubt sind nur Pausen wie [pause:800ms].",
                    )
                i = close + 1
                continue
            if ch == "]":
                raise AnnotationError(
                    text, i, r"Für eine wörtliche Klammer bitte \] verwenden."
                )
            if start <= i < end:
                fragments.append(ch)
            i += 1
        flush()
        if len(parts) > group_start:
            first = next((p for p in parts[group_start:] if p.is_speech), None)
            if parts[-1].is_speech:
                parts[-1].gap_after_ms = 650
                parts[-1].boundary = "paragraph"
            groups.append(
                (
                    len(parts) - 1,
                    bool(first and first.text.startswith(("„", "“", '"', "»"))),
                )
            )
        paragraph_start = next_start
    for (ending, dialogue), (_, next_dialogue) in zip(groups, groups[1:]):
        if dialogue and next_dialogue and parts[ending].is_speech:
            parts[ending].gap_after_ms = 350
            parts[ending].boundary = "dialogue"
    if not any(p.is_speech for p in parts):
        raise ValueError("Bitte auch gesprochenen Text eingeben oder markieren.")
    if len(parts) > MAX_PARTS:
        raise ValueError(
            "Der Text enthält zu viele einzelne Abschnitte oder Anweisungen (maximal 500)."
        )
    if parts[-1].is_speech:
        parts[-1].gap_after_ms = 0
        parts[-1].boundary = "end"
    return parts


def capabilities() -> dict:
    return {
        "engine": "qwen3-tts-base",
        "annotations": ["pause:800ms"],
        "scope": "position",
        "audio_processing": True,
        "whispering": False,
        "laughter": False,
        "max_text_length": 20_000,
    }
