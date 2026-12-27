"""Deadlines for speech-to-text and text-to-speech.

A model call that hangs would leave the caller in silence until the call's hard cap. These wrappers turn a
hang into TimeoutError, which the session already handles: a failed transcript counts as empty, and a failed
sentence is retried once and then ends the reply.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fsva.clock import Clock, with_timeout
from fsva.providers.base import SpeechToText, TextToSpeech


class DeadlineStt:
    def __init__(self, inner: SpeechToText, clock: Clock, seconds: float):
        self._inner, self._clock, self.seconds = inner, clock, seconds

    async def push(self, pcm: bytes) -> None:
        await self._inner.push(pcm)

    async def transcribe(self) -> str:
        return await with_timeout(self._clock, self._inner.transcribe(), self.seconds)

    async def reset(self) -> None:
        await self._inner.reset()


class DeadlineTts:
    """The deadline is per chunk: a long sentence may take longer in total, a stall may not."""

    def __init__(self, inner: TextToSpeech, clock: Clock, seconds: float):
        self._inner, self._clock, self.seconds = inner, clock, seconds

    @property
    def sample_rate(self) -> int:
        return self._inner.sample_rate

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        it = self._inner.speak(text).__aiter__()
        try:
            while True:
                try:
                    chunk = await with_timeout(self._clock, it.__anext__(), self.seconds)
                except StopAsyncIteration:
                    return
                yield chunk
        finally:
            await _close(it)


async def _close(it: AsyncIterator[bytes]) -> None:
    """Close the inner stream. After a timeout its cancelled step needs a tick to unwind before it can close."""
    aclose = getattr(it, "aclose", None)
    if aclose is None:
        return
    for _ in range(5):
        try:
            await aclose()
            return
        except RuntimeError:  # "asynchronous generator is already running"
            await asyncio.sleep(0)
