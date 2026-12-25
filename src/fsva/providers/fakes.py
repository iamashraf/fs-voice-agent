"""Scripted providers for tests: no network, no models, delays on the injected clock."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Mapping, Sequence

import numpy as np

from fsva.agents.definition import TRANSFER_TOOL
from fsva.clock import Clock
from fsva.providers.base import ChatMessage, LlmEvent, TokenDelta, ToolCallRequest, ToolSchema

CODE_STEP = 2000


def code_amplitude(code: int) -> int:
    """Fake caller speech is a constant level; the level encodes which scripted words it is."""
    return CODE_STEP * (code + 1)


class FakeStt:
    """Maps the level of pushed speech frames back to scripted text, in order heard."""

    def __init__(self, texts: Mapping[int, str], clock: Clock | None = None, delay_s: float = 0.0):
        self._texts = dict(texts)
        self._clock = clock
        self._delay = delay_s
        self._buf = bytearray()
        self.transcribes = 0
        self.busy = 0
        self.max_busy = 0

    async def push(self, pcm: bytes) -> None:
        self._buf += pcm

    async def transcribe(self) -> str:
        self.busy += 1
        self.max_busy = max(self.max_busy, self.busy)
        try:
            if self._clock is not None and self._delay:
                await self._clock.sleep(self._delay)
            self.transcribes += 1
            return self._decode(bytes(self._buf))
        finally:
            self.busy -= 1

    async def reset(self) -> None:
        self._buf.clear()

    def _decode(self, pcm: bytes) -> str:
        x = np.frombuffer(pcm, dtype="<i2")
        codes: list[int] = []
        for i in range(0, x.size - 159, 160):
            level = float(np.median(np.abs(x[i : i + 160])))
            if level < CODE_STEP / 2:
                continue
            code = round(level / CODE_STEP) - 1
            if not codes or codes[-1] != code:
                codes.append(code)
        return " ".join(t for c in codes if (t := self._texts.get(c, "")))


Script = str | Sequence[LlmEvent] | Exception


class FakeLlm:
    def __init__(
        self, clock: Clock, replies: Sequence[Script], first_token_s: float = 0.3, token_s: float = 0.02
    ):
        self._clock = clock
        self._replies = list(replies)
        self._first = first_token_s
        self._token = token_s
        self.calls: list[list[dict[str, object]]] = []
        self.tools_seen: list[list[str]] = []
        self.cancelled = 0

    async def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]:
        self.calls.append([{k: v for k, v in m.items() if k in ("role", "content")} for m in history])
        self.tools_seen.append([str(t["function"]["name"]) for t in tools])
        script = self._replies.pop(0) if self._replies else ""
        try:
            await self._clock.sleep(self._first)
            if isinstance(script, Exception):
                raise script
            events: Sequence[LlmEvent] = (
                [TokenDelta(w + " ") for w in script.split()] if isinstance(script, str) else script
            )
            for i, ev in enumerate(events):
                if i:
                    await self._clock.sleep(self._token)
                yield ev
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


class FakeTts:
    """A 440 Hz tone, ms_per_word long per word, in two chunks."""

    def __init__(self, ms_per_word: int = 200, rate: int = 8000):
        self._ms = ms_per_word
        self._rate = rate
        self.fail = False
        self.spoken: list[str] = []

    @property
    def sample_rate(self) -> int:
        return self._rate

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        if self.fail:
            raise RuntimeError("tts down")
        self.spoken.append(text)
        n = len(text.split()) * self._ms * self._rate // 1000
        t = np.arange(n) / self._rate
        pcm = (3000 * np.sin(2 * math.pi * 440 * t)).astype("<i2").tobytes()
        half = (len(pcm) // 4) * 2
        yield pcm[:half]
        yield pcm[half:]


DEMO_CALLER_LINES = (
    "What time do you open on Saturday?",
    "Actually, what about Sunday?",
    "Can I talk to a person please?",
)


class ScriptedStt:
    """Fake-mode STT. Any speech-level audio in an utterance yields that utterance's scripted line.

    What the caller says is ignored: utterance n gets lines[n], the last line repeats. Lets a SIP
    test tone or a human with a softphone drive the same real code path with no model.
    """

    def __init__(self, lines: Sequence[str] = DEMO_CALLER_LINES, level: int = 500):
        self._lines = list(lines)
        self._level = level
        self._n = 0
        self._voiced = False

    async def push(self, pcm: bytes) -> None:
        x = np.frombuffer(pcm, dtype="<i2")
        self._voiced = self._voiced or (
            x.size > 0 and float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) > self._level
        )

    async def transcribe(self) -> str:
        return self._lines[min(self._n, len(self._lines) - 1)] if self._voiced else ""

    async def reset(self) -> None:
        if self._voiced:
            self._n += 1
        self._voiced = False


class RuleLlm:
    """Fake-mode LLM: a few keyword rules, so the reply is recognisable and the transfer tool is used."""

    SATURDAY = "We are open on Saturdays from nine to five. We are closed on Sundays and holidays."
    SUNDAY = "Sorry, we are closed on Sundays."
    TRANSFER = "Sure, I am connecting you to a person now."
    OTHER = "Thanks for calling. Anything else?"

    def __init__(self, clock: Clock, first_token_s: float = 0.1, token_s: float = 0.02):
        self._clock = clock
        self._first = first_token_s
        self._token = token_s

    async def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]:
        last = history[-1] if history else {}
        if last.get("role") == "tool":
            return
        said = str(last.get("content", "")).lower()
        events: list[LlmEvent]
        if "person" in said:
            events = [TokenDelta(w + " ") for w in self.TRANSFER.split()]
            events.append(ToolCallRequest("t1", TRANSFER_TOOL, {"reason": "caller asked"}))
        else:
            text = self.SATURDAY if "saturday" in said else self.SUNDAY if "sunday" in said else self.OTHER
            events = [TokenDelta(w + " ") for w in text.split()]
        await self._clock.sleep(self._first)
        for i, ev in enumerate(events):
            if i:
                await self._clock.sleep(self._token)
            yield ev
