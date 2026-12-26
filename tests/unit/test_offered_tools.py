"""The engine offers the model only the tools whose when= matches the latest caller message."""

from __future__ import annotations

import asyncio

import pytest

from fsva.agents.support import agent as support
from fsva.clock import FakeClock
from fsva.providers.base import ToolCallRequest
from fsva.providers.fakes import FakeLlm, Script
from fsva.replies.base import Message, ReplyEvent, ReplyRequest, ToolStarted
from fsva.replies.plain import PlainReplyEngine

HOURS = "What time do you open on Saturday?"


async def _run(scripts: list[Script], said: str) -> tuple[list[ReplyEvent], FakeLlm]:
    clock = FakeClock()
    llm = FakeLlm(clock, scripts)
    out: list[ReplyEvent] = []

    async def go() -> None:
        async for ev in PlainReplyEngine(llm, support, clock, "c1").reply(
            ReplyRequest(1, [Message("user", said)], {})
        ):
            out.append(ev)

    task = asyncio.create_task(go())
    for _ in range(100):
        if task.done():
            break
        await clock.advance(0.1)
    await task
    return out, llm


@pytest.mark.parametrize(
    ("said", "offered"),
    [
        (HOURS, []),
        ("My username is jsmith, what is my account status?", ["account_status"]),
        ("Can I talk to a person?", ["transfer_to_person"]),
        ("Thanks, goodbye.", ["end_call"]),
    ],
)
async def test_offers_only_matching_tools(said: str, offered: list[str]) -> None:
    _, llm = await _run(["Ok."], said)
    assert llm.tools_seen == [offered]


async def test_plain_question_is_one_llm_call() -> None:
    _, llm = await _run(["We open at nine."], HOURS)
    assert len(llm.calls) == 1


async def test_unoffered_tool_call_is_still_guarded() -> None:
    events, _ = await _run([[ToolCallRequest("t1", "end_call", {})], "We open at nine."], HOURS)
    assert not any(isinstance(e, ToolStarted) for e in events)
