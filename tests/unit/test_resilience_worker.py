"""Auth compare, worker admit/start, call task cleanup and the worker id default."""

from __future__ import annotations

import asyncio
import logging
import socket

import pytest
from aiohttp.test_utils import TestClient, TestServer

from fsva.clock import FakeClock
from fsva.dispatcher.auth import KEY_HEADER, same_secret
from fsva.dispatcher.server import Dispatcher
from fsva.session.session import Session
from fsva.testing import open_roster
from fsva.transport.base import EndReason
from fsva.transport.earshot import EarshotCall
from fsva.worker import main as worker_main
from fsva.worker import worker as worker_mod
from fsva.worker.factory import fake_providers
from fsva.worker.transports import EarshotTransport
from fsva.worker.worker import Worker, WorkerConfig

CAFE = "caf" + chr(0xE9)
BYTE = "bad" + chr(0xDC80) + "key"  # what aiohttp gives for an invalid UTF-8 byte in a header
BAD = [CAFE, BYTE, chr(0xDCFF), ""]


def _worker(**kw: object) -> Worker:
    clock = FakeClock()
    return Worker(WorkerConfig(static_token="tok", **kw), fake_providers(clock), clock=clock)  # type: ignore[arg-type]


def test_same_secret_never_raises_on_non_ascii_or_surrogates() -> None:
    assert same_secret(CAFE, CAFE)
    assert not same_secret(CAFE, "cafe")
    assert not same_secret(BYTE, "x")
    assert same_secret(BYTE, BYTE)


async def _raw_status(server: TestServer, request_line: str, header: bytes) -> int:
    reader, writer = await asyncio.open_connection(server.host, server.port)
    writer.write(request_line.encode() + b"\r\nHost: x\r\nContent-Length: 0\r\n" + header + b"\r\n\r\n")
    await writer.drain()
    status = int((await reader.readline()).split()[1])
    writer.close()
    return status


BAD_BYTES = [b"caf\xc3\xa9", b"bad\xffkey", b"\x80"]  # valid UTF-8 non-ASCII, then invalid bytes


@pytest.mark.parametrize("bad", BAD_BYTES)
async def test_dispatcher_endpoints_answer_401_for_a_bad_key(bad: bytes) -> None:
    server = TestServer(Dispatcher("secret", open_roster()).app())
    await server.start_server()
    try:
        for line in ("POST /v1/calls HTTP/1.1", "GET /v1/workers HTTP/1.1"):
            assert await _raw_status(server, line, KEY_HEADER.encode() + b": " + bad) == 401
    finally:
        await server.close()


@pytest.mark.parametrize("bad", BAD_BYTES)
async def test_worker_earshot_answers_401_for_a_bad_token(bad: bytes) -> None:
    w = _worker()
    server = TestServer(w.app())
    await server.start_server()
    try:
        header = b"X-Channel-UUID: u1\r\nAuthorization: Bearer " + bad
        assert await _raw_status(server, "GET /earshot HTTP/1.1", header) == 401
    finally:
        await server.close()
    assert w.admit("u1", bad.decode("utf-8", "surrogateescape")) is None


async def test_admit_keeps_the_reservation_when_the_agent_fails_to_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = _worker(agents=("support",))
    assert w.reserve("u1", "support", "t1") is None

    def boom(name: str) -> object:
        raise KeyError(name)

    monkeypatch.setattr(worker_mod, "load_agent", boom)
    with pytest.raises(KeyError):
        w.admit("u1", "t1")
    assert "u1" in w.reservations


async def test_a_crashing_call_task_leaves_calls_empty_and_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def run(self: Session) -> None:
        raise RuntimeError("session blew up")

    monkeypatch.setattr(Session, "run", run)
    w = _worker()
    live = w.admit("u1", "tok")
    assert live is not None and live.task is not None
    with caplog.at_level(logging.INFO):
        await asyncio.wait({live.task})
        await asyncio.sleep(0)
    assert w.calls == {}
    assert "call_task_failed" in caplog.text and "RuntimeError" in caplog.text


async def test_calls_entry_is_gone_even_when_close_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    w = _worker()
    live = w.admit("u1", "tok")
    assert live is not None and live.task is not None

    async def bad_close() -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(live.call, "close", bad_close)
    await asyncio.sleep(0)
    assert isinstance(live.call, EarshotCall)
    live.call._end(EndReason.HANGUP)
    await asyncio.wait({live.task}, timeout=2)
    assert w.calls == {}


async def test_failed_attach_does_not_leak_the_socket_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    w = _worker()
    async with TestClient(TestServer(w.app())) as client:

        async def attach(self: object, sock: object) -> None:
            raise RuntimeError("attach failed")

        monkeypatch.setattr(EarshotCall, "attach", attach)
        try:
            headers = {"Authorization": "Bearer tok", "X-Channel-UUID": "u9"}
            async with client.ws_connect("/earshot", headers=headers):
                await asyncio.sleep(0.05)
        except Exception:
            pass
        await asyncio.sleep(0.05)
        assert isinstance(w._transport, EarshotTransport)
        assert w._transport.sockets == set()


def test_worker_id_defaults_to_the_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "box-7")
    assert worker_main._config({}, "t").worker_id == "box-7"
    assert worker_main._config({"FSVA_WORKER_ID": "w9"}, "t").worker_id == "w9"


def test_unknown_agent_stops_startup_with_a_clear_message() -> None:
    with pytest.raises(SystemExit, match="nope"):
        worker_main._config({"FSVA_AGENTS": "support,nope"}, "t")
    assert worker_main._config({"FSVA_AGENTS": "support"}, "t").agents == ("support",)


async def test_drain_survives_a_refused_fallback_transfer() -> None:
    w = _worker(drain_s=0.0)
    live = w.admit("u1", "tok")
    assert live is not None

    async def refuse(dest: str) -> None:
        raise RuntimeError("transfer refused")

    live.call.transfer = refuse  # type: ignore[method-assign,assignment]
    await w.drain()
    await live.call.close()
