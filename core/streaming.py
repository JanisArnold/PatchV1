"""Token stream to sentences, so TTS can speak sentence one while the model
is still generating sentence two. Ported unchanged from V0
(main:patch/streaming.py), where it was already correct.
"""
from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"([.!?]+[\"')\]]?)(\s|$)")
# Don't speak fragments like "Dr." or "1." as complete sentences.
_MIN_SENTENCE_CHARS = 12


class SentenceAssembler:
    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, token: str) -> list[str]:
        """Add a token; return any sentences completed by it."""
        self._buffer += token
        sentences: list[str] = []
        search_from = 0
        while True:
            match = _SENTENCE_END.search(self._buffer, search_from)
            if match is None:
                break
            end = match.end(1)
            candidate = self._buffer[:end].strip()
            if len(candidate) < _MIN_SENTENCE_CHARS:
                # Probably an abbreviation or a very short fragment; merge it
                # into the next sentence instead of speaking it alone.
                search_from = end
                continue
            sentences.append(candidate)
            self._buffer = self._buffer[end:].lstrip()
            search_from = 0
        return sentences

    def flush(self) -> list[str]:
        """Return whatever is left after the stream ends."""
        remainder = self._buffer.strip()
        self._buffer = ""
        return [remainder] if remainder else []
