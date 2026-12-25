"""Contract harnesses: the same tests run against every CallAudio implementation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np
import pytest

from fsva.clock import FakeClock, settle
from fsva.transport.base import CallAudio, CallControl, CallEvent, CallInfo, EndReason
from fsva.transport.earshot import EarshotCall
from fsva.transport.earshot_sim import EarshotSim
from fsva.transport.fake import FakeCallAudio, FakeCallControl


class Harness(Protocol):
    @property
    def clock(self) -> FakeClock: ...
    @property
    def audio(self) -> CallAudio: ...
    @property
    def control(self) -> CallControl: ...
    @property
    def events(self) -> list[CallEvent]: ...

    def say(self, pcm: bytes) -> None: ...
    def drop(self) -> None: ...
    async def restore(self) -> None: ...
    def hangup(self) -> None: ...
    def heard_levels(self) -> list[int]: ...


def _levels(frames: list[bytes]) -> list[int]:
    return [int(np.median(np.abs(np.frombuffer(f, dtype="<i2")))) for f in frames]


@dataclass
class FakeHarness:
    clock: FakeClock
    audio: FakeCallAudio
    control: FakeCallControl
    events: list[CallEvent] = field(default_factory=list)

    def say(self, pcm: bytes) -> None:
        self.audio.say(pcm)

    def drop(self) -> None:
        self.audio.drop_connection()

    async def restore(self) -> None:
        self.audio.restore_connection()

    def hangup(self) -> None:
        self.audio.hangup()

    def heard_levels(self) -> list[int]:
        return _levels(self.audio.pcm_frames)


@dataclass
class SimHarness:
    clock: FakeClock
    audio: EarshotCall
    control: EarshotCall
    sim: EarshotSim
    events: list[CallEvent] = field(default_factory=list)

    def say(self, pcm: bytes) -> None:
        self.sim.say(pcm)

    def drop(self) -> None:
        self.sim.drop()

    async def restore(self) -> None:
        await self.sim.connect()

    def hangup(self) -> None:
        self.sim.hangup()

    def heard_levels(self) -> list[int]:
        return _levels(self.sim.frames)


async def _collect(h: Harness) -> None:
    async for ev in h.audio.events():
        h.events.append(ev)


@pytest.fixture(params=["fake", "earshot-sim"])
async def harness(request: pytest.FixtureRequest) -> AsyncIterator[Harness]:
    import asyncio

    clock = FakeClock()
    h: Harness
    if request.param == "fake":
        fake = FakeCallAudio(clock)
        h = FakeHarness(clock, fake, FakeCallControl(fake, clock))
    else:
        call = EarshotCall(CallInfo("call-1", 8000, {}), clock)
        sim = EarshotSim(clock, call)
        await sim.connect()
        h = SimHarness(clock, call, call, sim)
    task = asyncio.create_task(_collect(h))
    await settle()
    yield h
    task.cancel()
    if isinstance(h, SimHarness):
        await h.audio.close()
        h.sim.stop()
    elif isinstance(h, FakeHarness):
        h.audio.end(EndReason.HANGUP)
    await settle()
