"""Text helpers for spoken output: TTS language choice and sentence splitting."""

import re

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
# Sentence end: . ? ! or the Devanagari danda (।). It only counts when followed by
# whitespace or the end of the buffer, so "2.5" or "e.g." mid-word never splits.
_END = re.compile(r"[.?!।]")


def pick_tts_language(text: str) -> str:
    return "hi-IN" if _DEVANAGARI.search(text) else "en-IN"


def split_sentences(buffer: str) -> tuple[list[str], str]:
    """Split off complete sentences; return them and the unfinished remainder."""
    done: list[str] = []
    start = 0
    for m in _END.finditer(buffer):
        end = m.end()
        if end < len(buffer) and not buffer[end].isspace():
            continue
        sentence = buffer[start:end].strip()
        if sentence:
            done.append(sentence)
        start = end
    return done, buffer[start:]
