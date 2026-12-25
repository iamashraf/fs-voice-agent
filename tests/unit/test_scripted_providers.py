"""Fake-mode providers: deterministic text from speech-level audio, keyword replies."""

import asyncio

import numpy as np

from fsva.clock import FakeClock, settle
from fsva.providers.base import TokenDelta, ToolCallRequest
from fsva.providers.fakes import DEMO_CALLER_LINES, RuleLlm, ScriptedStt

LOUD = (np.sin(np.arange(1600) * 0.2) * 6000).astype("<i2").tobytes()
QUIET = b"\x00" * 3200


async def test_scripted_stt_gives_one_line_per_voiced_utterance_and_repeats_the_last() -> None:
    stt = ScriptedStt()
    got = []
    for _ in range(4):
        await stt.reset()
        await stt.push(LOUD)
        got.append(await stt.transcribe())
    assert got == [*DEMO_CALLER_LINES, DEMO_CALLER_LINES[-1]]


async def test_scripted_stt_ignores_silence_and_does_not_burn_a_line() -> None:
    stt = ScriptedStt()
    await stt.reset()
    await stt.push(QUIET)
    assert await stt.transcribe() == ""
    await stt.reset()
    await stt.push(LOUD)
    assert await stt.transcribe() == DEMO_CALLER_LINES[0]


async def _ask(said: str) -> list[object]:
    clock = FakeClock()
    out: list[object] = []

    async def run() -> None:
        async for ev in RuleLlm(clock).reply([{"role": "user", "content": said}], []):
            out.append(ev)

    task = asyncio.create_task(run())
    for _ in range(40):
        await settle()
        await clock.advance(0.1)
    await task
    return out


async def test_rule_llm_answers_saturday_with_the_opening_hours() -> None:
    text = "".join(e.text for e in await _ask(DEMO_CALLER_LINES[0]) if isinstance(e, TokenDelta))
    assert text.strip() == RuleLlm.SATURDAY


async def test_rule_llm_transfers_when_asked_for_a_person() -> None:
    events = await _ask(DEMO_CALLER_LINES[2])
    assert any(isinstance(e, ToolCallRequest) and e.name == "transfer_to_person" for e in events)
