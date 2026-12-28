"""Worker and dispatcher over real localhost sockets (scenarios 12, 14, 15; draining; restart)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable

import aiohttp
import pytest
from aiohttp.test_utils import TestServer
from earshot_client import EarshotClient

from fsva.clock import RealClock
from fsva.dispatcher.server import KEY_HEADER, Dispatcher
from fsva.replies.base import Message
from fsva.testing import TEST_WORKER_KEY, logged_reasons, open_roster, worker_key_for
from fsva.transport.earshot import EarshotCall
from fsva.worker.control import ControlClient
from fsva.worker.factory import fake_providers
from fsva.worker.worker import Worker, WorkerConfig

KEY = "test-key"


async def _post(url: str, body: dict[str, object], key: str = KEY) -> tuple[int, dict[str, str]]:
    async with (
        aiohttp.ClientSession() as http,
        http.post(url, data=json.dumps(body), headers={KEY_HEADER: key}) as r,
    ):
        text = await r.text()
        return r.status, (json.loads(text) if r.status == 200 else {"body": text})


async def _wait(pred: Callable[[], bool], limit_s: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + limit_s
    while not pred():
        if loop.time() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


@pytest.fixture
async def worker_server() -> AsyncIterator[tuple[Worker, TestServer]]:
    worker = Worker(WorkerConfig(static_token="tok", capacity=20), fake_providers(RealClock()))
    server = TestServer(worker.app())
    await server.start_server()
    yield worker, server
    await server.close()


async def test_s12_twenty_concurrent_calls_no_dropped_audio(worker_server: tuple[Worker, TestServer]) -> None:
    worker, server = worker_server
    url = str(server.make_url("/earshot"))
    clients = [EarshotClient(url, f"call-{i:02d}", "tok") for i in range(20)]
    assert all(await asyncio.gather(*(c.connect() for c in clients)))
    await asyncio.sleep(1.6)
    assert len(worker.calls) == 20
    lives = list(worker.calls.values())
    await _wait(lambda: all(len(lc.session.history) == 1 for lc in lives))
    assert all(
        lc.session.history
        == [
            Message(
                "assistant",
                "Hi, this is the automated assistant for Acme. Calls may be monitored or analyzed. How can I help?",
            )
        ]
        for lc in lives
    )
    assert all(c.played_ms >= 1000 for c in clients)  # every caller heard the whole greeting
    await asyncio.gather(*(c.stop() for c in clients))
    await _wait(lambda: not worker.calls)
    assert [lc.session.dropped_frames for lc in lives] == [0] * 20
    assert [lc.call.gap_frames for lc in lives] == [0] * 20


async def test_token_and_channel_uuid_must_match(worker_server: tuple[Worker, TestServer]) -> None:
    worker, server = worker_server
    url = str(server.make_url("/earshot"))
    bad = EarshotClient(url, "call-x", "wrong")
    assert not await bad.connect() and bad.status == 401
    ok = EarshotClient(url, "call-y", "tok")
    assert await ok.connect()
    await _wait(lambda: "call-y" in worker.calls)
    other = EarshotClient(url, "call-y", "tok-other")
    assert not await other.connect()  # a live call keeps its own token
    await ok.stop()


async def test_reconnect_within_hold_keeps_session(worker_server: tuple[Worker, TestServer]) -> None:
    worker, server = worker_server
    url = str(server.make_url("/earshot"))
    c = EarshotClient(url, "call-r", "tok")
    assert await c.connect()
    await _wait(lambda: "call-r" in worker.calls)
    live = worker.calls["call-r"]
    await c.close()  # close without stop: lost connection
    await asyncio.sleep(0.5)
    again = EarshotClient(url, "call-r", "tok")
    assert await again.connect()
    await asyncio.sleep(0.3)
    assert isinstance(live.call, EarshotCall)
    assert worker.calls["call-r"] is live and live.call.connects == 2
    await again.stop()


@pytest.fixture
async def dispatcher_server() -> AsyncIterator[tuple[Dispatcher, TestServer]]:
    d = Dispatcher(KEY, open_roster(), reservation_ttl_s=0.4)
    server = TestServer(d.app())
    await server.start_server()
    yield d, server
    await server.close()


async def _worker_with_control(
    d_server: TestServer, worker_id: str, capacity: int, ttl: float = 0.4
) -> tuple[Worker, ControlClient, asyncio.Task[None]]:
    w = Worker(
        WorkerConfig(
            worker_id=worker_id,
            public_url=f"ws://{worker_id}/earshot",
            capacity=capacity,
            reservation_ttl_s=ttl,
        ),
        fake_providers(RealClock()),
    )
    ctl = ControlClient(
        w, str(d_server.make_url("/v1/workers")), worker_key_for(worker_id), heartbeat_s=0.1, retry_s=0.1
    )
    task = asyncio.create_task(ctl.run())
    await asyncio.wait_for(ctl.registered.wait(), 2)
    return w, ctl, task


async def test_dispatcher_rejects_missing_key(dispatcher_server: tuple[Dispatcher, TestServer]) -> None:
    _, server = dispatcher_server
    status, _ = await _post(
        str(server.make_url("/v1/calls")), {"call_uuid": "a", "agent": "support"}, key="nope"
    )
    assert status == 401


async def test_s14_hangup_while_placing_reservation_expires(
    dispatcher_server: tuple[Dispatcher, TestServer],
) -> None:
    d, server = dispatcher_server
    w, _, task = await _worker_with_control(server, "w1", capacity=1)
    calls = str(server.make_url("/v1/calls"))
    status, first = await _post(calls, {"call_uuid": "call-a", "agent": "support"})
    assert status == 200 and len(first["token"]) >= 43  # 32 random bytes
    assert (await _post(calls, {"call_uuid": "call-b", "agent": "support"}))[0] == 503
    await asyncio.sleep(0.6)  # the caller hung up: call-a never connects
    assert w.free == 1 and [r.call_uuid for r in d.registry.expire()] == ["call-a"]
    assert w.admit("call-a", first["token"]) is None  # an expired token is refused
    assert (await _post(calls, {"call_uuid": "call-b", "agent": "support"}))[0] == 200
    task.cancel()


async def test_call_flood_gets_503_and_a_no_capacity_reason_when_no_worker_has_room(
    dispatcher_server: tuple[Dispatcher, TestServer], caplog: pytest.LogCaptureFixture
) -> None:
    _, server = dispatcher_server
    calls = str(server.make_url("/v1/calls"))
    with caplog.at_level(logging.INFO):
        assert (await _post(calls, {"call_uuid": "flood-1", "agent": "support"}))[
            0
        ] == 503  # no worker at all
        _, _, task = await _worker_with_control(server, "w1", capacity=1)
        assert (await _post(calls, {"call_uuid": "flood-2", "agent": "support"}))[0] == 200
        assert (await _post(calls, {"call_uuid": "flood-3", "agent": "support"}))[0] == 503  # full
    task.cancel()
    assert logged_reasons(caplog) == [
        {"call_uuid": "flood-1", "reason": "NO_CAPACITY", "agent": "support"},
        {"call_uuid": "flood-3", "reason": "NO_CAPACITY", "agent": "support"},
    ]


async def test_s15_first_worker_silent_second_takes_call(
    dispatcher_server: tuple[Dispatcher, TestServer],
) -> None:
    d, server = dispatcher_server
    _, _, task_b = await _worker_with_control(server, "w-b", capacity=2)
    async with (
        aiohttp.ClientSession() as http,
        http.ws_connect(
            server.make_url("/v1/workers"), headers={KEY_HEADER: worker_key_for("w-a")}
        ) as silent,
    ):
        await silent.send_str(
            json.dumps(
                {
                    "type": "register",
                    "worker_id": "w-a",
                    "address": "ws://w-a/earshot",
                    "agents": ["support"],
                    "capacity": 10,
                    "calls": [],
                }
            )
        )
        await _wait(lambda: "w-a" in d.registry.workers)
        status, body = await _post(
            str(server.make_url("/v1/calls")), {"call_uuid": "call-1", "agent": "support"}
        )
        assert status == 200 and body["worker_id"] == "w-b"
        # the placement script's retry excludes the first worker it tried
        status, body = await _post(
            str(server.make_url("/v1/calls")), {"call_uuid": "call-2", "agent": "support", "exclude": ["w-b"]}
        )
        assert status == 503
    task_b.cancel()


async def test_text_format_for_lua(dispatcher_server: tuple[Dispatcher, TestServer]) -> None:
    _, server = dispatcher_server
    _, _, task = await _worker_with_control(server, "w1", capacity=1)
    async with (
        aiohttp.ClientSession() as http,
        http.post(
            server.make_url("/v1/calls?format=text"),
            data=json.dumps({"call_uuid": "c", "agent": "support"}),
            headers={KEY_HEADER: KEY},
        ) as r,
    ):
        parts = (await r.text()).split()
    assert parts[:3] == ["ok", "w1", "ws://w1/earshot"] and len(parts[3]) >= 43
    task.cancel()


async def test_draining_worker_gets_no_calls_and_transfers_leftovers() -> None:
    d = Dispatcher(KEY, open_roster())
    dserver = TestServer(d.app())
    await dserver.start_server()
    w = Worker(
        WorkerConfig(worker_id="w1", static_token="tok", capacity=2, drain_s=0.3), fake_providers(RealClock())
    )
    wserver = TestServer(w.app())
    await wserver.start_server()
    ctl = ControlClient(
        w, str(dserver.make_url("/v1/workers")), TEST_WORKER_KEY, heartbeat_s=0.1, retry_s=0.1
    )
    task = asyncio.create_task(ctl.run())
    await asyncio.wait_for(ctl.registered.wait(), 2)
    c = EarshotClient(str(wserver.make_url("/earshot")), "call-d", "tok")
    assert await c.connect()
    await w.drain()
    assert d.registry.workers["w1"].draining
    assert (await _post(str(dserver.make_url("/v1/calls")), {"call_uuid": "n", "agent": "support"}))[0] == 503
    await _wait(lambda: any(cmd.get("action") == "transfer" for cmd in c.commands))
    assert c.commands[0]["to"] == "fsva_to_fallback"
    await c.stop()
    task.cancel()
    await wserver.close()
    await dserver.close()


async def test_dispatcher_restart_workers_reregister_with_calls() -> None:
    d1 = Dispatcher(KEY, open_roster())
    s1 = TestServer(d1.app())
    await s1.start_server()
    port = s1.port
    w = Worker(WorkerConfig(worker_id="w1", static_token="tok", capacity=3), fake_providers(RealClock()))
    wserver = TestServer(w.app())
    await wserver.start_server()
    ctl = ControlClient(
        w, f"http://127.0.0.1:{port}/v1/workers", TEST_WORKER_KEY, heartbeat_s=0.1, retry_s=0.1
    )
    task = asyncio.create_task(ctl.run())
    await asyncio.wait_for(ctl.registered.wait(), 2)
    c = EarshotClient(str(wserver.make_url("/earshot")), "call-keep", "tok")
    assert await c.connect()
    await s1.close()  # dispatcher dies; the running call is not affected
    d2 = Dispatcher(KEY, open_roster())
    s2 = TestServer(d2.app(), port=port)
    await s2.start_server()
    await _wait(lambda: "w1" in d2.registry.workers)
    assert d2.registry.workers["w1"].calls == {"call-keep"}
    assert "call-keep" in w.calls
    await c.stop()
    task.cancel()
    await wserver.close()
    await s2.close()
