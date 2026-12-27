"""A model call that never returns must end in an error the session already handles, not in silence."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from fsva.clock import FakeClock, settle
from fsva.providers.deadline import DeadlineStt, DeadlineTts


class HangingStt:
    def __init__(self) -> None:
        self.pushed: list[bytes] = []
        self.resets = 0
        self.cancelled = False

    async def push(self, pcm: bytes) -> None:
        self.pushed.append(pcm)

    async def transcribe(self) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return "never"

    async def reset(self) -> None:
        self.resets += 1


class SlowTts:
    """Yields the given chunks, waiting gap_s on the injected clock before each."""

    sample_rate = 8000

    def __init__(self, clock: FakeClock, gaps: list[float]) -> None:
        self._clock, self._gaps = clock, gaps
        self.closed = False

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        try:
            for i, gap in enumerate(self._gaps):
                await self._clock.sleep(gap)
                yield bytes([i]) * 4
        finally:
            self.closed = True


async def test_stt_that_hangs_raises_timeout_after_its_deadline_and_is_cancelled() -> None:
    clock, inner = FakeClock(), HangingStt()
    stt = DeadlineStt(inner, clock, 5.0)
    task = asyncio.ensure_future(stt.transcribe())
    await clock.advance(4.9)
    assert not task.done()
    await clock.advance(0.2)
    with pytest.raises(TimeoutError):
        await _finish(task)
    await settle()
    assert inner.cancelled


async def test_stt_push_and_reset_pass_straight_through() -> None:
    inner = HangingStt()
    stt = DeadlineStt(inner, FakeClock(), 5.0)
    await stt.push(b"ab")
    await stt.reset()
    assert inner.pushed == [b"ab"] and inner.resets == 1


async def test_tts_chunks_pass_through_when_each_arrives_in_time() -> None:
    clock = FakeClock()
    tts = DeadlineTts(SlowTts(clock, [1.0, 1.0, 1.0]), clock, 5.0)
    got: list[bytes] = []

    async def drain() -> None:
        async for c in tts.speak("hi"):
            got.append(c)

    task = asyncio.ensure_future(drain())
    await clock.advance(3.5)
    await _finish(task)
    assert got == [b"\x00" * 4, b"\x01" * 4, b"\x02" * 4]
    assert tts.sample_rate == 8000


async def test_tts_total_time_over_the_deadline_is_fine_if_every_gap_is_under_it() -> None:
    clock = FakeClock()
    tts = DeadlineTts(SlowTts(clock, [4.0] * 4), clock, 5.0)  # 16 s in total
    task = asyncio.ensure_future(_collect(tts))
    await clock.advance(16.5)
    assert len(await _finish(task)) == 4


async def test_tts_that_stalls_between_chunks_raises_timeout_and_closes_the_inner_stream() -> None:
    clock = FakeClock()
    inner = SlowTts(clock, [1.0, 99.0])
    tts = DeadlineTts(inner, clock, 5.0)
    task = asyncio.ensure_future(_collect(tts))
    await clock.advance(1.5)
    await clock.advance(5.5)
    with pytest.raises(TimeoutError):
        await _finish(task)
    await settle()
    assert inner.closed


async def test_tts_that_never_starts_raises_timeout() -> None:
    clock = FakeClock()
    tts = DeadlineTts(SlowTts(clock, [99.0]), clock, 5.0)
    task = asyncio.ensure_future(_collect(tts))
    await clock.advance(5.5)
    with pytest.raises(TimeoutError):
        await _finish(task)


async def _finish[T](task: asyncio.Future[T]) -> T:
    """The result of a task that must already be done. A missing deadline fails here instead of hanging."""
    done, _ = await asyncio.wait({task}, timeout=1.0)
    assert done, "still waiting: no deadline fired"
    return task.result()


async def _collect(tts: DeadlineTts) -> list[bytes]:
    return [c async for c in tts.speak("hi")]
