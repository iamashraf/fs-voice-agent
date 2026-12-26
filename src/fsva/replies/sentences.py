"""Split streamed LLM text into chunks so TTS can start early: the first chunk may end at a clause."""

from __future__ import annotations

import re

_TAIL = "[\"')\\]]*"
_BOUNDARY = re.compile(
    rf"(?P<sentence>[.!?]+{_TAIL}\s+)"
    # a clause mark needs a space after it, so 1,500 and 9:30 stay whole
    r"|(?P<clause>(?:[,;:]|\s[-\N{EN DASH}\N{EM DASH}]+|[\N{EN DASH}\N{EM DASH}])\s+)"
)
# a.m., p.m., U.S., Mr., Dr., St. ...: a period here does not end a sentence
_ABBREVIATION = re.compile(rf"(?:\b(?:[a-z]\.){{2,}}|\b(?:mr|mrs|ms|dr|st|vs)\.){_TAIL}\s*$", re.IGNORECASE)


class SentenceSplitter:
    def __init__(self, min_words: int = 2, clause_first: bool = True, min_clause_words: int = 3):
        self._buf = ""
        self._min = min_words
        self._clause_first = clause_first
        self._min_clause = min_clause_words
        self._emitted = False

    def push(self, text: str) -> list[str]:
        self._buf += text
        out: list[str] = []
        start = pos = 0
        while m := _BOUNDARY.search(self._buf, pos):
            pos = m.end()
            clause = m.lastgroup == "clause"
            if clause and (self._emitted or not self._clause_first):
                continue
            candidate = self._buf[start:pos].strip()
            enough = len(candidate.split()) >= (self._min_clause if clause else self._min)
            if enough and (clause or not _ABBREVIATION.search(candidate)):
                out.append(candidate)
                start, self._emitted = pos, True
        self._buf = self._buf[start:]
        return out

    def flush(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []
