"""End of turn v1: silence thresholds plus a simple text rule (spec section 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


@dataclass(frozen=True)
class TurnSettings:
    speech_start_ms: int = 96
    preroll_ms: int = 300
    transcribe_after_ms: int = 300
    commit_after_ms: int = 600
    max_pause_ms: int = 1500
    threshold: float = 0.5


class Signal(Enum):
    SPEECH_START = "speech_start"  # opens a turn
    SPEECH_RESUME = "speech_resume"  # speech again inside an open turn: pending commit is void
    TRANSCRIBE = "transcribe"
    COMMIT_CHECK = "commit_check"
    COMMIT_FORCE = "commit_force"


class SpeechTracker:
    """Turns per-window speech probabilities into turn signals. Pure: no clock, no I/O."""

    def __init__(self, settings: TurnSettings, window_ms: int):
        self._s = settings
        self._w = window_ms
        self.reset()

    def reset(self) -> None:
        self.in_turn = False
        self.speaking = False  # inside a speech run (gaps shorter than transcribe_after_ms included)
        self.voiced = False  # the last window was speech
        self.speech_ms = 0
        self.silence_ms = 0
        self._run = 0
        self._fired: set[Signal] = set()

    def window(self, prob: float) -> list[Signal]:
        s = self._s
        out: list[Signal] = []
        self.voiced = prob >= s.threshold
        if self.voiced:
            self._run += self._w
            if self.speaking:
                self.speech_ms += self._w
                self.silence_ms = 0
            elif self._run >= s.speech_start_ms:
                out.append(Signal.SPEECH_RESUME if self.in_turn else Signal.SPEECH_START)
                self.in_turn = self.speaking = True
                self.speech_ms, self.silence_ms = self._run, 0
                self._fired.clear()
            return out
        self._run = 0
        if not self.in_turn:
            return out
        self.silence_ms += self._w
        if self.speaking and self.silence_ms >= s.transcribe_after_ms:
            self.speaking = False
        for limit, sig in (
            (s.transcribe_after_ms, Signal.TRANSCRIBE),
            (s.commit_after_ms, Signal.COMMIT_CHECK),
            (s.max_pause_ms, Signal.COMMIT_FORCE),
        ):
            if self.silence_ms >= limit and sig not in self._fired:
                self._fired.add(sig)
                out.append(sig)
        return out


class EndOfTurn(Protocol):
    async def judge(self, audio: bytes, text: str) -> float: ...


UNFINISHED = frozenset({"and", "but", "so", "because", "um", "the"})


class RuleEndOfTurn:
    """1.0 = turn looks finished. Ignores a final full stop: Whisper adds one to everything."""

    async def judge(self, audio: bytes, text: str) -> float:
        words = re.findall(r"[a-z']+", text.lower())
        return 0.0 if words and words[-1] in UNFINISHED else 1.0
