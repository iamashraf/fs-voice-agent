"""The dispatcher's worker table: one shared key opens the control socket. These tests pin what a key holder
cannot do (answer for, release or clear another socket's reservations, claim a huge capacity, hold two ids on one
socket). They do NOT stop a second socket from registering an id that is already live: that still replaces the
registry entry and `_sockets[id]`, and closing it needs per-worker keys (a decision for the user)."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import aiohttp
import pytest
from aiohttp import WSCloseCode
from aiohttp.test_utils import TestClient, TestServer

from fsva.clock import FakeClock
from fsva.dispatcher.auth import KEY_HEADER
from fsva.dispatcher.registry import Registry
from fsva.dispatcher.server import Dispatcher
from fsva.testing import TEST_WORKER_KEY, open_roster

KEY = "k"


async def _connect(c: TestClient[Any, Any], worker_id: str, **fields: Any) -> aiohttp.ClientWebSocketResponse:
    ws = await c.ws_connect("/v1/workers", headers={KEY_HEADER: TEST_WORKER_KEY})
    msg = {
        "type": "register",
        "worker_id": worker_id,
        "address": f"ws://{worker_id}/e",
        "agents": ["support"],
    }
    await ws.send_str(json.dumps({**msg, "capacity": 4, **fields}))
    return ws


async def _closed_with(ws: aiohttp.ClientWebSocketResponse) -> int | None:
    msg = await asyncio.wait_for(ws.receive(), 2)
    return ws.close_code if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) else None


async def _registered(d: Dispatcher, worker_id: str) -> None:
    for _ in range(100):
        if worker_id in d.registry.workers:
            return
        await asyncio.sleep(0.01)  # the server handles the register message on its own task
    raise AssertionError(f"{worker_id} never registered")


@pytest.mark.parametrize("capacity", [-1, 257, 10**9, "many", None, 1.5, True])
async def test_a_register_with_a_capacity_outside_0_to_256_is_refused(capacity: object) -> None:
    d = Dispatcher(KEY, open_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _connect(c, "w1", capacity=capacity)
        assert await _closed_with(ws) in (WSCloseCode.POLICY_VIOLATION, WSCloseCode.UNSUPPORTED_DATA)
        assert "w1" not in d.registry.workers


@pytest.mark.parametrize("capacity", [0, 1, 8, 256])
async def test_a_register_with_a_capacity_inside_the_range_is_kept(capacity: int) -> None:
    d = Dispatcher(KEY, open_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _connect(c, "w1", capacity=capacity)
        await _registered(d, "w1")
        assert d.registry.workers["w1"].capacity == capacity
        await ws.close()


async def _ask_w1_while_w2_answers(d: Dispatcher, w2_reply_type: str) -> tuple[Any, str]:
    """w1 gets a reserve and stays silent; w2 sends the answer for w1's req_id. Returns (place result, req_id)."""
    async with TestClient(TestServer(d.app())) as c:
        w1 = await _connect(c, "w1")
        w2 = await _connect(c, "w2", agents=["other"])
        await _registered(d, "w1")
        await _registered(d, "w2")
        placing = asyncio.create_task(d.place("call-1", "support", set()))
        req = json.loads((await asyncio.wait_for(w1.receive(), 2)).data)
        await w2.send_str(json.dumps({"type": w2_reply_type, "req_id": req["req_id"]}))
        result = await placing
        await w1.close()
        await w2.close()
        return result, str(req["req_id"])


async def test_another_worker_cannot_answer_a_reserve_that_was_sent_to_a_different_worker() -> None:
    d = Dispatcher(KEY, open_roster(), reserve_timeout_s=0.3)
    result, _ = await _ask_w1_while_w2_answers(d, "reserved")
    assert result is None  # w1 never answered: the call is not placed on w1 because w2 said so


async def test_a_new_socket_of_the_same_worker_id_cannot_answer_a_reserve_sent_on_the_old_one() -> None:
    d = Dispatcher(KEY, open_roster(), reserve_timeout_s=0.3)
    async with TestClient(TestServer(d.app())) as c:
        old = await _connect(c, "w1")
        await _registered(d, "w1")
        placing = asyncio.create_task(d.place("call-1", "support", set()))
        req = json.loads((await asyncio.wait_for(old.receive(), 2)).data)
        new = await _connect(c, "w1", address="ws://w1-new/e")  # a restart, or a thief with the shared key
        await asyncio.sleep(0.05)
        await new.send_str(json.dumps({"type": "reserved", "req_id": req["req_id"]}))
        assert await placing is None
        await old.close()
        await new.close()


async def test_the_reserve_request_id_cannot_be_guessed_from_a_counter() -> None:
    d = Dispatcher(KEY, open_roster(), reserve_timeout_s=0.2)
    _, first = await _ask_w1_while_w2_answers(d, "refused")
    _, second = await _ask_w1_while_w2_answers(d, "refused")
    assert first != second and len(first) >= 16 and not re.fullmatch(r"r\d+", first)


def _reg() -> Registry:
    reg = Registry(FakeClock())
    reg.register("w1", "ws://w1/e", {"support"}, capacity=2, calls=set())
    reg.register("w2", "ws://w2/e", {"support"}, capacity=2, calls=set())
    return reg


def test_a_call_ended_from_another_worker_leaves_the_reservation_alone() -> None:
    reg = _reg()
    reg.reserve("c1", "w1", "support", "t")
    reg.call_ended("w2", "c1")
    assert "c1" in reg.reservations and reg.free("w1") == 1


def test_a_call_ended_from_the_owner_clears_its_reservation() -> None:
    reg = _reg()
    reg.reserve("c1", "w1", "support", "t", sock=11)
    reg.call_ended("w1", "c1", sock=11)
    assert "c1" not in reg.reservations and reg.free("w1") == 2


def test_a_call_ended_from_another_socket_of_the_same_worker_id_leaves_the_reservation_alone() -> None:
    reg = _reg()
    reg.reserve("c1", "w1", "support", "t", sock=11)
    reg.call_ended("w1", "c1", sock=12)
    assert "c1" in reg.reservations


def test_a_heartbeat_listing_another_workers_call_leaves_that_reservation_alone() -> None:
    reg = _reg()
    reg.reserve("c1", "w1", "support", "t")
    reg.heartbeat("w2", {"c1"})
    assert "c1" in reg.reservations and reg.free("w1") == 1


def test_a_heartbeat_listing_its_own_reserved_call_turns_it_into_a_call() -> None:
    reg = _reg()
    reg.reserve("c1", "w1", "support", "t")
    reg.heartbeat("w1", {"c1"})
    assert "c1" not in reg.reservations and reg.free("w1") == 1


def test_a_register_never_inherits_a_drain_the_worker_resends_it_after_registering() -> None:
    reg = _reg()
    reg.set_draining(
        "w1"
    )  # the old socket is still connected: a restart can register before the dispatcher notices
    reg.register("w1", "ws://w1-new/e", {"support"}, capacity=2, calls=set())
    assert reg.workers["w1"].draining is False


def test_a_restart_under_the_same_id_after_the_old_socket_closed_is_placeable_again() -> None:
    reg = _reg()
    reg.set_draining("w1")
    reg.disconnected("w1")  # SIGTERM: the draining worker's socket closed
    reg.register("w1", "ws://w1-new/e", {"support"}, capacity=2, calls=set())
    assert reg.workers["w1"].draining is False
    assert "w1" in [w.worker_id for w in reg.candidates("support", set())]


async def test_one_socket_cannot_register_a_second_worker_id() -> None:
    d = Dispatcher(KEY, open_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _connect(c, "w1")
        await _registered(d, "w1")
        await ws.send_str(
            json.dumps({"type": "register", "worker_id": "w2", "address": "ws://x/e", "agents": ["support"]})
        )
        assert await _closed_with(ws) == WSCloseCode.POLICY_VIOLATION
        assert "w2" not in d.registry.workers


async def test_the_same_socket_may_register_its_own_worker_id_again() -> None:
    d = Dispatcher(KEY, open_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _connect(c, "w1")
        await _registered(d, "w1")
        await ws.send_str(
            json.dumps(
                {"type": "register", "worker_id": "w1", "address": "ws://w1-b/e", "agents": ["support"]}
            )
        )
        for _ in range(100):
            if d.registry.workers["w1"].address == "ws://w1-b/e":
                break
            await asyncio.sleep(0.01)
        assert d.registry.workers["w1"].address == "ws://w1-b/e"
        await ws.close()


async def test_the_control_socket_sends_its_own_pings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    real = aiohttp.web.WebSocketResponse

    def spy(**kw: Any) -> Any:
        seen.append(kw)
        return real(**kw)

    monkeypatch.setattr("fsva.dispatcher.server.web.WebSocketResponse", spy)
    d = Dispatcher(KEY, open_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _connect(c, "w1")
        await _registered(d, "w1")
        await ws.close()
    assert seen and seen[0].get("heartbeat", 0) > 4.0  # more than twice the worker's 2 s heartbeat
