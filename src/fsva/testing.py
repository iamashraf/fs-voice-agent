"""Test rig: a session wired to fakes on a fake clock. Used by unit and contract tests."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from fsva.agents.definition import Agent
from fsva.clock import FakeClock, settle
from fsva.dispatcher.roster import Roster, RosterEntry
from fsva.providers.fakes import FakeLlm, FakeStt, FakeTts, Script, code_amplitude
from fsva.replies.plain import PlainReplyEngine
from fsva.session.session import Session, SessionSettings, State
from fsva.transport.base import CallInfo, EndReason
from fsva.transport.earshot import EarshotCall
from fsva.transport.earshot_sim import EarshotSim
from fsva.transport.fake import FakeCallAudio, FakeCallControl
from fsva.turn.endpoint import RuleEndOfTurn
from fsva.turn.vad import EnergyVad
from fsva.worker.factory import make_engine


def worker_key_for(worker_id: str) -> str:
    """The key the test roster holds for this worker id."""
    return f"test-key-{worker_id}-".ljust(40, "x")


TEST_WORKER_KEY = worker_key_for("w1")
TEST_WORKER_IDS = ("w1", "w2", "w3", "w-a", "w-b", "w")


def open_roster(*worker_ids: str) -> Roster:
    """A roster with one entry per id, each with its own key (worker_key_for). For tests only."""
    return Roster(
        [
            RosterEntry(
                i,
                hashlib.sha256(worker_key_for(i).encode()).hexdigest(),
                f"ws://{i}/earshot",
                ("support", "other"),
                256,
            )
            for i in worker_ids or TEST_WORKER_IDS
        ]
    )


def logged_reasons(caplog: Any) -> list[dict[str, Any]]:
    """Fields of every reason event a test captured with caplog."""
    records: list[logging.LogRecord] = caplog.records
    return [r.__dict__["fsva_fields"] for r in records if r.__dict__.get("fsva_event") == "reason"]


def speech_pcm(code: int, ms: int, rate: int = 8000) -> bytes:
    return np.full(rate * ms // 1000, code_amplitude(code), dtype="<i2").tobytes()


def silence_pcm(ms: int, rate: int = 8000) -> bytes:
    return b"\x00" * (rate * ms // 1000 * 2)


@dataclass
class Rig:
    clock: FakeClock
    audio: FakeCallAudio
    control: FakeCallControl
    stt: FakeStt
    llm: FakeLlm
    tts: FakeTts
    session: Session
    task: asyncio.Task[EndReason]

    def state(self) -> State:
        return self.session.state  # a call, so mypy does not narrow it between awaits

    async def advance(self, seconds: float) -> None:
        await self.clock.advance(seconds)

    def say(self, code: int, ms: int) -> None:
        self.audio.say(speech_pcm(code, ms))

    def silence(self, ms: int) -> None:
        self.audio.say(silence_pcm(ms))

    async def until(self, pred: Callable[[], bool], max_s: float = 10.0, step: float = 0.02) -> None:
        waited = 0.0
        while not pred():
            if waited > max_s:
                raise AssertionError(f"condition not met within {max_s}s")
            await self.advance(step)
            waited += step


def test_agent() -> Agent:
    from fsva.agents.support import agent

    short = copy.copy(agent)
    short.greeting = "Hi, how can I help?"  # scenario timings assume a one second greeting
    return short


async def make_rig(
    replies: Sequence[Script] = (),
    texts: Mapping[int, str] | None = None,
    settings: SessionSettings | None = None,
    first_token_s: float = 0.3,
    agent: Agent | None = None,
) -> Rig:
    clock = FakeClock()
    audio = FakeCallAudio(clock)
    control = FakeCallControl(audio, clock)
    stt = FakeStt(texts or {})
    llm = FakeLlm(clock, replies, first_token_s=first_token_s)
    tts = FakeTts()
    agent = agent or test_agent()
    engine = make_engine(agent, llm, clock, audio.info.call_id)
    session = Session(
        agent=agent,
        audio=audio,
        control=control,
        stt=stt,
        tts=tts,
        engine=engine,
        vad=EnergyVad(),
        eot=RuleEndOfTurn(),
        clock=clock,
        settings=settings,
    )
    task = asyncio.create_task(session.run())
    await settle()
    return Rig(clock, audio, control, stt, llm, tts, session, task)


@dataclass
class EarshotRig:
    """A session over EarshotCall talking to the mod_earshot simulator."""

    clock: FakeClock
    call: EarshotCall
    sim: EarshotSim
    llm: FakeLlm
    session: Session
    task: asyncio.Task[EndReason]

    def state(self) -> State:
        return self.session.state

    async def advance(self, seconds: float) -> None:
        await self.clock.advance(seconds)

    def say(self, code: int, ms: int) -> None:
        self.sim.say(speech_pcm(code, ms))

    async def until(self, pred: Callable[[], bool], max_s: float = 10.0) -> None:
        waited = 0.0
        while not pred():
            if waited > max_s:
                raise AssertionError(f"condition not met within {max_s}s")
            await self.advance(0.02)
            waited += 0.02


async def make_earshot_rig(
    replies: Sequence[Script] = (), texts: Mapping[int, str] | None = None, call_id: str = "call-1"
) -> EarshotRig:
    clock = FakeClock()
    call = EarshotCall(CallInfo(call_id, 8000, {}), clock)
    sim = EarshotSim(clock, call)
    await sim.connect()
    llm = FakeLlm(clock, replies)
    agent = test_agent()
    session = Session(
        agent=agent,
        audio=call,
        control=call,
        stt=FakeStt(texts or {}),
        tts=FakeTts(),
        engine=PlainReplyEngine(llm, agent, clock=clock, call_id=call_id),
        vad=EnergyVad(),
        eot=RuleEndOfTurn(),
        clock=clock,
    )
    task = asyncio.create_task(session.run())
    await settle()
    return EarshotRig(clock, call, sim, llm, session, task)
