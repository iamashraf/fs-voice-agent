"""In-memory CallAudio on a test clock. clear() empties a list; nothing touches a network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass

from fsva.audio import FRAME_MS, frame_bytes, pcm_ms
from fsva.clock import Clock
from fsva.transport.base import (
    AudioIn,
    CallEnded,
    CallEvent,
    CallInfo,
    ConnectionLost,
    ConnectionRestored,
    Dtmf,
    EndReason,
    Played,
)


@dataclass
class _Utterance:
    uid: str
    data: bytearray
    pos: int = 0
    finished: bool = False
    reported: int = -1


class FakeCallAudio:
    """Plays one 20 ms frame per clock tick and reports Played every played_every_ms."""

    def __init__(
        self, clock: Clock, call_id: str = "call-1", sample_rate: int = 8000, played_every_ms: int = 100
    ):
        self._info = CallInfo(call_id, sample_rate, {})
        self._clock = clock
        self._fb = frame_bytes(sample_rate)
        self._every = played_every_ms
        self._q: asyncio.Queue[CallEvent] = asyncio.Queue()
        self._caller = bytearray()
        self._play: list[_Utterance] = []
        self._ticker: asyncio.Task[None] | None = None
        self._ended = False
        self.lost = False
        self.gap_frames = 0
        # what the caller heard, for assertions
        self.frames: list[tuple[float, str]] = []
        self.pcm_frames: list[bytes] = []
        self.completed: list[str] = []
        self.completed_times: dict[str, float] = {}
        self.clears = 0
        self.clear_times: list[float] = []
        self.clear_results: list[list[Played]] = []

    @property
    def info(self) -> CallInfo:
        return self._info

    async def events(self) -> AsyncIterator[CallEvent]:
        if self._ticker is None and not self._ended:
            self._ticker = asyncio.create_task(self._tick())
        while True:
            ev = await self._q.get()
            yield ev
            if isinstance(ev, CallEnded):
                return

    async def play(self, utterance_id: str, pcm: bytes) -> None:
        if self._ended:
            return
        if self._play and self._play[-1].uid == utterance_id and not self._play[-1].finished:
            self._play[-1].data += pcm
        else:
            self._play.append(_Utterance(utterance_id, bytearray(pcm)))

    async def finish(self, utterance_id: str) -> None:
        for u in self._play:
            if u.uid == utterance_id:
                u.finished = True
                return
        self._play.append(_Utterance(utterance_id, bytearray(), finished=True))

    async def clear(self) -> Sequence[Played]:
        rate = self._info.sample_rate
        out = [Played(u.uid, pcm_ms(u.pos, rate)) for u in self._play]
        self._play.clear()
        self.clears += 1
        self.clear_times.append(self._clock.now())
        self.clear_results.append(out)
        return out

    # --- test driver: the caller's side --------------------------------------------
    def say(self, pcm: bytes) -> None:
        self._caller += pcm

    def press(self, digit: str) -> None:
        self._q.put_nowait(Dtmf(digit))

    def hangup(self) -> None:
        self.end(EndReason.HANGUP)

    def drop_connection(self) -> None:
        self.lost = True
        self._q.put_nowait(ConnectionLost())

    def restore_connection(self) -> None:
        self.lost = False
        self._q.put_nowait(ConnectionRestored())

    def end(self, reason: EndReason) -> None:
        if self._ended:
            return
        self._ended = True
        self._play.clear()
        self._q.put_nowait(CallEnded(reason))
        if self._ticker is not None:
            self._ticker.cancel()

    # --- the module side ----------------------------------------------------------
    async def _tick(self) -> None:
        rate = self._info.sample_rate
        while not self._ended:
            await self._clock.sleep(FRAME_MS / 1000)
            frame = bytes(self._caller[: self._fb])
            del self._caller[: self._fb]
            if self.lost:
                self.gap_frames += 1
                frame = b""
            self._q.put_nowait(AudioIn(frame.ljust(self._fb, b"\x00"), self._clock.now()))
            self._play_one_frame(rate)

    def _play_one_frame(self, rate: int) -> None:
        if not self._play:
            self.pcm_frames.append(b"\x00" * self._fb)
            return
        u = self._play[0]
        left = len(u.data) - u.pos
        start = u.pos
        if left >= self._fb:
            u.pos += self._fb
        elif u.finished:
            u.pos = len(u.data)  # a short remnant counts as played (padded)
        else:
            self.pcm_frames.append(b"\x00" * self._fb)
            return
        self.pcm_frames.append(bytes(u.data[start : u.pos]).ljust(self._fb, b"\x00"))
        self.frames.append((self._clock.now(), u.uid))
        done = u.finished and u.pos == len(u.data)
        ms = pcm_ms(u.pos, rate)
        if not self.lost and (done or ms - max(u.reported, 0) >= self._every):
            u.reported = ms
            self._q.put_nowait(Played(u.uid, ms))
        if done:
            self._play.pop(0)
            self.completed.append(u.uid)
            self.completed_times[u.uid] = self._clock.now()


class FakeCallControl:
    def __init__(self, audio: FakeCallAudio, clock: Clock):
        self._audio = audio
        self._clock = clock
        self.transfers: list[str] = []
        self.hangups = 0
        self.refuse = False  # transfer() raises, like a module that answers ok:false
        self.action_times: list[float] = []

    async def transfer(self, destination: str) -> None:
        self.transfers.append(destination)
        if self.refuse:
            raise RuntimeError("transfer refused")
        self.action_times.append(self._clock.now())
        self._audio.end(EndReason.TRANSFERRED)

    async def hangup(self) -> None:
        self.hangups += 1
        self.action_times.append(self._clock.now())
        self._audio.end(EndReason.HANGUP)
