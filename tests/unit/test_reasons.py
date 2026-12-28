"""Closed Reason enum: one {"event": "reason"} log line at each place the code blocks or ends something."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from fsva.agents.support import EMERGENCY_LINE
from fsva.agents.support import agent as support
from fsva.clock import FakeClock, RealClock
from fsva.providers.base import LlmEvent, TokenDelta, ToolCallRequest
from fsva.providers.fakes import FakeLlm
from fsva.reasons import Reason
from fsva.replies.base import Message, ReplyRequest
from fsva.replies.plain import PlainReplyEngine
from fsva.session.session import SessionSettings
from fsva.testing import Rig, logged_reasons, make_rig
from fsva.worker.factory import fake_providers
from fsva.worker.worker import Worker, WorkerConfig


def test_reason_is_a_closed_set_with_the_agreed_names() -> None:
    assert {r.name for r in Reason} == {
        "TOOL_BLOCKED_WHEN", "TOOL_BLOCKED_SPOKEN", "CALL_CAP", "NO_ANSWER", "CONNECTION_LOST",
        "WORKER_FALLBACK", "DRAIN_TRANSFER", "NO_CAPACITY", "TRANSFER", "EMERGENCY", "ABUSE_WARNED",
        "MODEL_TEXT_TOOL_CALL", "ESL_KEY_REJECTED",
    }  # fmt: skip
    assert all(r.value == r.name for r in Reason)


async def _plain(script: list[LlmEvent], said: str, extra: list[str] | None = None) -> None:
    clock = FakeClock()
    engine = PlainReplyEngine(FakeLlm(clock, [script, *(extra or ["Ok."])]), support, clock, "c1")
    req = ReplyRequest(2, [Message("user", said)], {})

    async def go() -> None:
        async for _ in engine.reply(req):
            pass

    task = asyncio.create_task(go())
    for _ in range(50):
        if task.done():
            break
        await clock.advance(0.1)
    await task


async def test_tool_blocked_when_logs_the_tool_and_no_caller_text(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        await _plain([ToolCallRequest("t1", "end_call", {})], "where is the secret store 5551234")
    assert logged_reasons(caplog) == [{"call_id": "c1", "reason": "TOOL_BLOCKED_WHEN", "tool": "end_call"}]
    assert "5551234" not in json.dumps([r.__dict__["fsva_fields"] for r in caplog.records])


async def test_tool_blocked_spoken_logs_the_tool(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        await _plain([ToolCallRequest("t1", "account_status", {"username": "bob"})], "is my account locked")
    assert logged_reasons(caplog) == [
        {"call_id": "c1", "reason": "TOOL_BLOCKED_SPOKEN", "tool": "account_status"}
    ]


async def test_emergency_line_then_end_call_logs_emergency(caplog: pytest.LogCaptureFixture) -> None:
    script: list[LlmEvent] = [TokenDelta(EMERGENCY_LINE + " "), ToolCallRequest("t1", "end_call", {})]
    with caplog.at_level(logging.INFO):
        await _plain(script, "my dad has a heart attack")
    assert logged_reasons(caplog) == [{"call_id": "c1", "reason": "EMERGENCY", "tool": "end_call"}]


async def test_plain_goodbye_is_not_an_emergency(caplog: pytest.LogCaptureFixture) -> None:
    script: list[LlmEvent] = [TokenDelta("Goodbye. "), ToolCallRequest("t1", "end_call", {})]
    with caplog.at_level(logging.INFO):
        await _plain(script, "no thanks, bye")
    assert logged_reasons(caplog) == []


async def test_transfer_is_logged_when_the_session_does_it(caplog: pytest.LogCaptureFixture) -> None:
    script: list[LlmEvent] = [
        TokenDelta("Let me connect you. "),
        ToolCallRequest("c1", "transfer_to_person", {"reason": "x"}),
    ]
    with caplog.at_level(logging.INFO):
        rig = await make_rig(replies=[script], texts={1: "i want a person"})
        await rig.advance(1.2)
        rig.say(1, 800)
        await rig.advance(5.0)
    assert logged_reasons(caplog) == [
        {"call_id": "call-1", "reason": "TRANSFER", "tool": "transfer_to_person"}
    ]


async def test_call_cap_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        rig = await make_rig(settings=SessionSettings(max_agent_s=20, no_answer_s=100))
        await rig.advance(25.0)
    assert logged_reasons(caplog) == [{"call_id": "call-1", "reason": "CALL_CAP"}]


async def _transfer_waiting_for_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> Rig:
    """A transfer was issued and the transport has not reported the end yet.

    The fake transfer would end the call at once, so no timer could ever matter in a test.
    """
    script: list[LlmEvent] = [
        TokenDelta("Let me connect you. "),
        ToolCallRequest("c1", "transfer_to_person", {"reason": "x"}),
    ]
    rig = await make_rig(
        replies=[script],
        texts={1: "i want a person"},
        settings=SessionSettings(max_agent_s=20, no_answer_s=100, close_wait_s=100),
    )

    async def transfer_without_end(destination: str) -> None:
        rig.control.transfers.append(destination)

    monkeypatch.setattr(rig.control, "transfer", transfer_without_end)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(5.0)
    assert rig.control.transfers
    return rig


_ONLY_TRANSFER = [{"call_id": "call-1", "reason": "TRANSFER", "tool": "transfer_to_person"}]


async def test_agent_cap_does_not_fire_after_a_transfer(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the 900 s agent cap (not the 960 s FreeSWITCH one) stays quiet after a transfer."""
    with caplog.at_level(logging.INFO):
        rig = await _transfer_waiting_for_the_end(monkeypatch)
        await rig.advance(60.0)  # well past max_agent_s
    assert logged_reasons(caplog) == _ONLY_TRANSFER


async def test_transfer_cancels_the_agent_cap_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defence 1 alone. Reads the timer table: the CLOSING guard of defence 2 would hide a leftover timer."""
    rig = await _transfer_waiting_for_the_end(monkeypatch)
    assert "max_agent" not in rig.session._timers._tasks


async def test_closing_session_ignores_a_live_agent_cap_timer(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defence 2 alone. Defence 1 is switched off by arming the timer again after the transfer."""
    with caplog.at_level(logging.INFO):
        rig = await _transfer_waiting_for_the_end(monkeypatch)
        rig.session._timers.set("max_agent", 5.0)
        await rig.advance(10.0)
    assert logged_reasons(caplog) == _ONLY_TRANSFER


async def test_no_answer_hangup_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        rig = await make_rig()
        await rig.advance(40.0)
    assert logged_reasons(caplog) == [{"call_id": "call-1", "reason": "NO_ANSWER"}]


async def test_reconnect_timeout_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        rig = await make_rig()
        await rig.advance(1.2)
        rig.audio.drop_connection()
        await rig.advance(9.5)
    assert logged_reasons(caplog) == [{"call_id": "call-1", "reason": "CONNECTION_LOST"}]


async def test_llm_failure_fallback_transfer_is_logged_as_worker_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        rig = await make_rig(
            replies=[RuntimeError("down"), RuntimeError("down")], texts={1: "what are your hours"}
        )
        await rig.advance(1.2)
        rig.say(1, 800)
        await rig.advance(6.0)
    assert logged_reasons(caplog) == [{"call_id": "call-1", "reason": "WORKER_FALLBACK"}]


async def test_tts_failure_fallback_transfer_is_logged_as_worker_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        rig = await make_rig(replies=["We open at nine."], texts={1: "what are your hours"})
        await rig.advance(1.2)
        rig.tts.fail = True
        rig.say(1, 800)
        await rig.advance(3.0)
    assert logged_reasons(caplog) == [{"call_id": "call-1", "reason": "WORKER_FALLBACK"}]


async def test_draining_hand_off_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    w = Worker(WorkerConfig(static_token="tok", drain_s=0.0), fake_providers(RealClock()))
    live = w.admit("u1", "tok")
    assert live is not None
    with caplog.at_level(logging.INFO):
        await w.drain()
    assert live.task is not None
    live.task.cancel()
    assert logged_reasons(caplog) == [{"call_uuid": "u1", "reason": "DRAIN_TRANSFER"}]
