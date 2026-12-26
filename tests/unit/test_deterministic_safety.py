"""Emergency and abuse turns are answered by the engine itself: no LLM call, fixed lines."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence

import pytest

from fsva.agents.support import EMERGENCY_LINE
from fsva.agents.support import agent as support
from fsva.clock import FakeClock
from fsva.providers.base import ChatMessage, LlmEvent, TokenDelta, ToolSchema
from fsva.reasons import Reason
from fsva.replies.base import CallAction, Message, ReplyEvent, ReplyRequest, TextDelta
from fsva.replies.plain import PlainReplyEngine
from fsva.testing import logged_reasons

WARNING = support.abuse_warning_line or ""
assert WARNING


class CountingLlm:
    def __init__(self) -> None:
        self.calls = 0

    async def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]:
        self.calls += 1
        yield TokenDelta("Ok. ")


async def _run(history: list[Message]) -> tuple[list[ReplyEvent], CountingLlm]:
    llm = CountingLlm()
    engine = PlainReplyEngine(llm, support, FakeClock(), "c1")
    return [ev async for ev in engine.reply(ReplyRequest(2, history, {}))], llm


def _text(events: list[ReplyEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, TextDelta))


@pytest.mark.parametrize(
    "said",
    ["I think I am having a heart attack", "My house is on fire, I need an ambulance!", "I can't breathe"],
)
async def test_emergency_says_the_line_and_hangs_up_with_no_llm(
    said: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        events, llm = await _run([Message("user", said)])
    assert _text(events) == EMERGENCY_LINE
    assert CallAction("hangup") in events
    assert llm.calls == 0
    assert logged_reasons(caplog) == [{"call_id": "c1", "reason": "EMERGENCY", "tool": "end_call"}]


@pytest.mark.parametrize("said", ["What is your return policy?", "Do you do emergency repairs?"])
async def test_normal_questions_are_not_emergencies(said: str) -> None:
    events, llm = await _run([Message("user", said)])
    assert llm.calls == 1 and _text(events) == "Ok. "


async def test_first_insult_warns_with_no_llm_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        events, llm = await _run([Message("user", "You are an idiot, this is completely useless")])
    assert _text(events) == WARNING
    assert not any(isinstance(e, CallAction) for e in events)
    assert llm.calls == 0
    assert logged_reasons(caplog) == [{"call_id": "c1", "reason": "ABUSE_WARNED"}]


@pytest.mark.parametrize("suffix", ["", " [interrupted]"])
async def test_second_insult_transfers_with_no_llm(suffix: str) -> None:
    history = [
        Message("assistant", support.greeting),
        Message("user", "You are an idiot"),
        Message("assistant", WARNING + suffix),
        Message("user", "You are a stupid idiot."),
    ]
    events, llm = await _run(history)
    assert _text(events) == support.transfer_line
    assert CallAction("transfer", "fsva_to_support") in events
    assert llm.calls == 0


async def test_polite_turn_after_a_warning_goes_to_the_llm() -> None:
    history = [
        Message("user", "shut up"),
        Message("assistant", WARNING),
        Message("user", "Sorry. What are your hours?"),
    ]
    events, llm = await _run(history)
    assert llm.calls == 1 and WARNING not in _text(events)


async def test_warning_is_not_repeated_once_given() -> None:
    history = [Message("user", "shut up"), Message("assistant", WARNING), Message("user", "shut up")]
    events, _ = await _run(history)
    assert WARNING not in _text(events)


async def test_insult_without_you_are_is_not_abuse() -> None:
    events, llm = await _run([Message("user", "Is this useless without a receipt?")])
    assert llm.calls == 1 and WARNING not in _text(events)


def test_abuse_warned_is_a_reason() -> None:
    assert Reason.ABUSE_WARNED.value == "ABUSE_WARNED"
