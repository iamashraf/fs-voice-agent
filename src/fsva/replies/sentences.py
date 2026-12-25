"""Split streamed LLM text into sentences so TTS can start on the first one."""

from __future__ import annotations

import re

_END = re.compile(r"[.!?]+[\"')\]]*\s+")


class SentenceSplitter:
    def __init__(self, min_words: int = 2):
        self._buf = ""
        self._min = min_words

    def push(self, text: str) -> list[str]:
        self._buf += text
        out: list[str] = []
        start = 0
        for m in _END.finditer(self._buf):
            candidate = self._buf[start : m.end()].strip()
            if len(candidate.split()) >= self._min:  # keeps "Dr. Smith" style fragments together
                out.append(candidate)
                start = m.end()
        self._buf = self._buf[start:]
        return out

    def flush(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []
