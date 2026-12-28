"""A call action's destination comes from the model: only a configured target reaches the dialplan or a log."""

from __future__ import annotations

import copy
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from fsva.agents.definition import Agent
from fsva.replies.base import CallAction, ReplyEvent, ReplyRequest, TextDelta
from fsva.testing import make_rig, test_agent

INJECTED = {
    "extension": "1001",
    "gateway": "sofia/gateway/x/0044123456",
    "separator": "a;b",
    "newline": "fsva_to_support\nhangup",
    "long": "x" * 5000,
    "empty": "",
}


async def _rig(monkeypatch: pytest.MonkeyPatch, action: CallAction, kind: str = "toy_dest") -> Any:
    from fsva.worker.factory import ENGINES

    class _Eng:
        async def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]:
            yield TextDelta("One moment. ")
            yield action

    monkeypatch.setattr(ENGINES, "_items", dict(ENGINES._items))
    ENGINES.register(kind, lambda agent, llm, clock, call_id, logger: _Eng())
    agent: Agent = copy.copy(test_agent())
    agent.engine = kind
    rig = await make_rig(texts={1: "hello"}, agent=agent)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(6.0)
    return rig


@pytest.mark.parametrize("value", INJECTED.values(), ids=INJECTED.keys())
async def test_an_injected_destination_goes_to_the_fallback_and_is_never_logged(
    value: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        rig = await _rig(monkeypatch, CallAction("transfer", value))
    assert rig.control.transfers == [rig.session.agent.fallback]
    assert [r for r in caplog.records if getattr(r, "fsva_event", "") == "transfer_destination_refused"]
    assert not value or value not in _logged(caplog.records)


async def test_a_none_destination_is_the_fallback_without_a_refusal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        rig = await _rig(monkeypatch, CallAction("transfer", None))
    assert rig.control.transfers == [rig.session.agent.fallback]
    assert not [r for r in caplog.records if getattr(r, "fsva_event", "") == "transfer_destination_refused"]


async def test_a_configured_destination_passes_unchanged_and_is_logged_by_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        rig = await _rig(monkeypatch, CallAction("transfer", "fsva_to_support"))
    assert rig.control.transfers == ["fsva_to_support"]
    assert not [r for r in caplog.records if getattr(r, "fsva_event", "") == "transfer_destination_refused"]
    logged = [r for r in caplog.records if getattr(r, "fsva_event", "") == "call_action"]
    assert logged[0].__dict__["fsva_fields"]["destination"] == "fsva_to_support"


async def test_a_failing_call_action_logs_the_exception_type_not_its_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from fsva.replies.actions import ACTIONS, ActionSpec

    async def run(control: Any, destination: str | None, agent: Agent) -> None:
        raise RuntimeError("CANARY-91bc")

    monkeypatch.setattr(ACTIONS, "_items", dict(ACTIONS._items))
    ACTIONS.register("toy_boom", ActionSpec(run))
    with caplog.at_level(logging.DEBUG):
        await _rig(monkeypatch, CallAction("toy_boom"), "toy_boom_engine")
    failed = [r for r in caplog.records if getattr(r, "fsva_event", "") == "call_action_failed"]
    assert failed and failed[0].__dict__["fsva_fields"]["error"] == "RuntimeError"
    assert "CANARY-91bc" not in caplog.text


def _logged(records: list[logging.LogRecord]) -> str:
    """What a log reader sees: each message and its structured fields. Not the record's own clock and ids
    (created, msecs, process, thread): a number such as 1001 can turn up in those by chance."""
    fmt = logging.Formatter()
    return "\n".join(
        r.getMessage()
        + " "
        + repr(r.__dict__.get("fsva_fields", ""))
        + " "
        + (fmt.formatException(r.exc_info) if r.exc_info else "")
        + " "
        + (r.exc_text or "")
        for r in records
    )


def test_the_logged_text_ignores_the_records_own_clock_and_ids_but_not_a_field_value() -> None:
    clean = logging.makeLogRecord({"msg": "x", "created": 1766001001.5, "process": 41001, "msecs": 1001.0})
    leaky = logging.makeLogRecord({"msg": "x", "fsva_fields": {"destination": "1001"}})
    assert "1001" not in _logged([clean])
    assert "1001" in _logged([leaky])
    try:
        raise RuntimeError("bad destination 1001")
    except RuntimeError:
        import sys

        raised = logging.makeLogRecord({"msg": "x", "exc_info": sys.exc_info()})
    assert "1001" in _logged([raised])
    assert "1001" in _logged([logging.makeLogRecord({"msg": "x", "exc_text": "Traceback ... 1001"})])
    assert "1001" in _logged([logging.makeLogRecord({"msg": "dest 1001"})])
