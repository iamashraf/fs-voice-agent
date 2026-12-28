"""Exception text can carry URLs, headers or request fragments: logs get the type name only."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from fsva.clock import FakeClock, settle
from fsva.dispatcher.auth import KEY_HEADER
from fsva.dispatcher.server import Dispatcher
from fsva.inbox import Inbox
from fsva.providers.fakes import FakeTts
from fsva.replies.base import ReplyRequest
from fsva.session.events import _Failed
from fsva.session.speaker import ReplyProducer
from fsva.testing import TEST_WORKER_KEY, make_rig, open_roster
from fsva.transport.base import CallInfo
from fsva.transport.earshot import EarshotCall
from fsva.transport.earshot_commands import CommandChannel
from fsva.worker import control as control_mod
from fsva.worker.control import ControlClient
from fsva.worker.factory import fake_providers
from fsva.worker.worker import Worker, WorkerConfig

CANARY = "CANARY-https://user:pw@h/x?k=v"
NAME = '"error":"CanaryError"'


class CanaryError(Exception):
    pass


def _boom(*_a: Any, **_k: Any) -> Any:
    raise CanaryError(CANARY)


def _clean(caplog: pytest.LogCaptureFixture) -> None:
    assert CANARY not in caplog.text
    assert NAME in caplog.text


class _BadWs:
    closed = False

    async def send(self, text: str) -> None:
        raise CanaryError(CANARY)

    async def send_str(self, text: str) -> None:
        raise ConnectionError(CANARY)

    async def close(self) -> None:
        pass


async def test_command_failed_logs_the_type_only() -> None:
    seen: list[dict[str, Any]] = []
    ch = CommandChannel(FakeClock(), lambda: _BadWs(), lambda: False, lambda ev, **f: seen.append(f))
    assert await ch.send({"action": "hangup"}) is False
    assert seen == [{"error": "CanaryError"}]


async def test_earshot_send_failed_on_clear_logs_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    call = EarshotCall(CallInfo("c", 8000, {}), FakeClock())
    call._ws = _BadWs()
    await call._send_clear()
    call._fence_timer and call._fence_timer.cancel()
    _clean(caplog)


async def test_earshot_send_failed_on_pump_logs_the_type_only(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level("INFO")
    call = EarshotCall(CallInfo("c", 8000, {}), FakeClock())
    call._ws = _BadWs()
    monkeypatch.setattr(call, "_pump_locked", _boom)
    await call._pump()
    _clean(caplog)


async def test_dispatcher_bad_control_message_logs_the_type_only(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level("INFO")
    d = Dispatcher("secret", open_roster())
    monkeypatch.setattr(d, "_register", lambda *a, **k: (_ for _ in ()).throw(ValueError(CANARY)))
    async with TestClient(TestServer(d.app())) as c:
        ws = await c.ws_connect("/v1/workers", headers={KEY_HEADER: TEST_WORKER_KEY})
        await ws.send_str(json.dumps({"type": "register", "worker_id": "w1"}))
        await ws.receive()
    assert CANARY not in caplog.text
    assert '"error":"ValueError"' in caplog.text


async def test_drain_transfer_failed_logs_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    clock = FakeClock()
    w = Worker(WorkerConfig(static_token="tok", drain_s=0.0), fake_providers(clock), clock=clock)
    live = w.admit("u1", "tok")
    assert live is not None
    live.call.transfer = _boom  # type: ignore[method-assign]
    await w.drain()
    await live.call.close()
    _clean(caplog)


def _client() -> ControlClient:
    clock = FakeClock()
    w = Worker(WorkerConfig(static_token="tok"), fake_providers(clock), clock=clock)
    return ControlClient(w, "ws://127.0.0.1:1/v1/workers", "k")


async def test_control_down_logs_the_type_only(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level("INFO")

    def ws_connect(self: object, url: str, **kw: Any) -> object:
        raise aiohttp.ClientError(CANARY)

    class _Stop(Exception):
        pass

    async def sleep(s: float) -> None:
        raise _Stop

    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", ws_connect)
    c = _client()
    c._sleep = sleep
    with pytest.raises(_Stop):
        await c.run()
    assert CANARY not in caplog.text
    assert '"error":"ClientError"' in caplog.text


async def test_control_send_failed_logs_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    c = _client()
    c._ws = _BadWs()  # type: ignore[assignment]

    await c._send({"type": "x"})
    assert CANARY not in caplog.text
    assert '"error":"ConnectionError"' in caplog.text
    assert control_mod  # module imported for the logger name


async def test_stt_error_logs_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    rig = await make_rig(replies=["hi"], texts={1: "x"})
    rig.stt.transcribe = _boom  # type: ignore[method-assign]
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(3.0)
    assert "stt_error" in caplog.text
    _clean(caplog)


async def test_tts_failure_and_refused_fallback_log_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    rig = await make_rig(replies=["We open at nine."], texts={1: "i want a person", 9: ""})
    await rig.advance(1.2)
    rig.tts.speak = _boom  # type: ignore[method-assign]
    rig.say(1, 800)
    await rig.advance(10.0)
    for event in ("tts_error", "reply_failed"):
        assert event in caplog.text
    _clean(caplog)


async def test_fallback_failed_logs_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    rig = await make_rig(replies=["hi"], texts={1: "x"})
    rig.control.transfer = _boom  # type: ignore[method-assign]

    async def crash(_item: object) -> None:
        raise RuntimeError("session crash")

    rig.session._handle = crash  # type: ignore[method-assign,assignment]
    rig.say(1, 800)
    await rig.advance(3.0)
    assert "fallback_failed" in caplog.text
    _clean(caplog)


def _producer(engine: Any, tts: Any) -> tuple[ReplyProducer, Inbox]:
    inbox = Inbox(10)
    p = ReplyProducer(
        engine=engine,
        tts=tts,
        inbox=inbox,
        rate=8000,
        log=logging.getLogger("fsva.speaker"),
        call_id="c",
        spawn=lambda coro: asyncio.create_task(coro),
    )
    return p, inbox


class _BadTts(FakeTts):
    async def speak(self, text: str) -> Any:
        raise CanaryError(CANARY)
        yield b""


class _BadEngine:
    async def reply(self, req: ReplyRequest) -> Any:
        raise CanaryError(CANARY)
        yield None


async def _failed(inbox: Inbox) -> _Failed:
    await settle()
    item = await asyncio.wait_for(inbox.get(), 1)
    assert isinstance(item, _Failed)
    return item


async def test_fixed_line_tts_failure_logs_and_reports_the_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    p, inbox = _producer(_BadEngine(), _BadTts())
    await p._run_fixed(1, "Hello there.")
    f = await _failed(inbox)
    assert f.error == "CanaryError"
    _clean(caplog)


async def test_engine_failure_logs_and_reports_the_type_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    p, inbox = _producer(_BadEngine(), FakeTts())
    await p._run_engine(1, None)  # type: ignore[arg-type]
    f = await _failed(inbox)
    assert f.error == "CanaryError"
    _clean(caplog)


async def _raises_canary() -> None:
    raise CanaryError(CANARY)


def _frames_clean(caplog: pytest.LogCaptureFixture, raiser: str) -> None:
    _clean(caplog)
    assert raiser in caplog.text  # frames: the raising function, file and line, no message


async def test_session_crash_logs_type_and_frames_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    rig = await make_rig(replies=["hi"], texts={1: "x"})

    async def crash_in_handle(_item: object) -> None:
        raise CanaryError(CANARY)

    rig.session._handle = crash_in_handle  # type: ignore[method-assign,assignment]
    rig.say(1, 800)
    await rig.advance(3.0)
    _frames_clean(caplog, "crash_in_handle")


async def test_session_task_failure_logs_type_and_frames_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    rig = await make_rig(replies=["hi"], texts={1: "x"})
    rig.session._spawn(_raises_canary())
    await settle()
    _frames_clean(caplog, "_raises_canary")


async def test_worker_call_task_failure_logs_type_and_frames_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    clock = FakeClock()
    w = Worker(WorkerConfig(static_token="tok"), fake_providers(clock), clock=clock)
    t = asyncio.ensure_future(_raises_canary())
    await asyncio.wait([t])
    w._task_done(t)
    _frames_clean(caplog, "_raises_canary")
