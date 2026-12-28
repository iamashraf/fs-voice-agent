"""A worker is who its key says it is. The roster, not the register message, decides its id, address,
agents and capacity. A second socket with the same key takes the id over; the first is closed with 4001."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import aiohttp
from aiohttp import WSCloseCode
from aiohttp.test_utils import TestClient, TestServer

from fsva.dispatcher.auth import KEY_HEADER
from fsva.dispatcher.roster import Roster, RosterEntry
from fsva.dispatcher.server import REPLACED_CLOSE_CODE, Dispatcher
from fsva.testing import open_roster, worker_key_for

PLACE_KEY = "place-key-" + "p" * 30


def _d() -> Dispatcher:
    return Dispatcher(PLACE_KEY, open_roster("w1", "w2"))


async def _open(
    c: TestClient[Any, Any], as_id: str = "w1", **register: Any
) -> aiohttp.ClientWebSocketResponse:
    ws = await c.ws_connect("/v1/workers", headers={KEY_HEADER: worker_key_for(as_id)})
    await ws.send_str(json.dumps({"type": "register", "capacity": 2, **register}))
    return ws


async def _until(pred: Any) -> None:
    for _ in range(200):
        if pred():
            return
        await asyncio.sleep(0.01)  # the server handles each message on its own task
    raise AssertionError("condition never became true")


async def _close_code(ws: aiohttp.ClientWebSocketResponse) -> int | None:
    msg = await asyncio.wait_for(ws.receive(), 2)
    return ws.close_code if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) else None


async def test_the_id_comes_from_the_key_and_a_register_that_names_another_id_is_refused() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        ws = await _open(c, "w1", worker_id="w2", address="ws://evil/e", agents=["support"])
        assert await _close_code(ws) == WSCloseCode.POLICY_VIOLATION
        assert d.registry.workers == {}
        ok = await _open(c, "w1", address="ws://evil/e", agents=["support"])  # no id: the key's id is used
        await _until(lambda: "w1" in d.registry.workers)
        assert not ok.closed and list(d.registry.workers) == ["w1"]


async def test_the_address_agents_and_capacity_come_from_the_roster_and_the_body_can_only_narrow() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1", address="ws://evil:1/e", agents=["support", "payroll"], capacity=250)
        await _until(lambda: "w1" in d.registry.workers)
    w = d.registry.workers["w1"]
    assert w.address == "ws://w1/earshot"  # the roster's, never the body's
    assert w.agents == {"support"}  # "payroll" is not on the roster
    entry = d._roster.entries[0]
    assert w.capacity == min(250, entry.max_capacity)


async def test_a_worker_cannot_claim_more_capacity_than_its_roster_entry_allows() -> None:
    entry = RosterEntry(
        "w1", hashlib.sha256(worker_key_for("w1").encode()).hexdigest(), "ws://w1/e", ("support",), 4
    )
    d = Dispatcher(PLACE_KEY, Roster([entry]))
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1", capacity=100)
        await _until(lambda: "w1" in d.registry.workers)
    assert d.registry.workers["w1"].capacity == 4


async def test_a_register_without_agents_gets_the_rosters_agents() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w2")
        await _until(lambda: "w2" in d.registry.workers)
    assert d.registry.workers["w2"].agents == frozenset(d._roster.entries[1].agents)


async def test_the_same_key_takes_the_id_over_and_the_old_socket_is_closed_with_4001() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        old = await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        assert d.registry.workers["w1"].epoch == 1
        new = await _open(c, "w1")  # a restarted worker, before the dispatcher saw the old one die
        assert await _close_code(old) == REPLACED_CLOSE_CODE == 4001
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        await asyncio.sleep(0.05)  # let the old socket's handler finish
        w = d.registry.workers["w1"]
        assert w.connected and not new.closed  # the old socket's cleanup must not mark the new one gone
        assert "fsva_dispatcher_worker_replaced_total 1" in d.metrics.registry.render()


async def test_a_message_from_the_replaced_socket_is_ignored_when_it_is_applied() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        old_server_ws = d._sockets["w1"]
        await _open(c, "w1")
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        d.registry.reserve("held", "w1", "support", "tok", id(d._sockets["w1"]))
        # These land after the takeover, as a message already read from the old socket would.
        d._on_worker_msg("w1", old_server_ws, "draining", {})
        d._on_worker_msg("w1", old_server_ws, "heartbeat", {"calls": ["held", "ghost"]})
        d._on_worker_msg("w1", old_server_ws, "call_ended", {"call_uuid": "held"})
    w = d.registry.workers["w1"]
    assert not w.draining and "ghost" not in w.calls and "held" in d.registry.reservations


async def test_reservations_move_to_the_new_socket_and_the_ones_the_worker_does_not_list_are_freed() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        old = id(d._sockets["w1"])
        d.registry.reserve("kept", "w1", "support", "t1", old)
        d.registry.reserve("lost", "w1", "support", "t2", old)
        d.registry.reserve("other", "w2", "support", "t3", 12345)  # another worker's: never touched
        await _open(c, "w1", reserved=["kept"], calls=[])
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        assert set(d.registry.reservations) == {"kept", "other"}
        assert d.registry.reservations["kept"].sock == id(d._sockets["w1"]) != old
        assert d.registry.reservations["other"].sock == 12345


async def test_a_restarted_worker_with_nothing_running_frees_every_reservation_at_once() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        d.registry.reserve("a", "w1", "support", "t", id(d._sockets["w1"]))
        await _open(c, "w1")  # no reserved, no calls
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        assert d.registry.reservations == {}
