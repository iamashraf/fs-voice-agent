"""A worker is who its key says it is. The roster, not the register message, decides its id, address,
agents and capacity. A second socket with the same key takes the id over; the first is closed with 4001."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
from typing import Any

import aiohttp
import pytest
from aiohttp import WSCloseCode
from aiohttp.test_utils import TestClient, TestServer

from fsva.clock import FakeClock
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


async def test_a_mute_old_socket_does_not_hold_up_the_takeover_and_its_pending_reserve_is_an_error() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")  # never read again: it will not answer the close frame
        await _until(lambda: "w1" in d.registry.workers)
        old_server_ws = d._sockets["w1"]
        hang = asyncio.Event()

        async def mute_close(**_: Any) -> bool:  # a peer that never answers the close frame
            await hang.wait()
            return True

        old_server_ws.close = mute_close  # type: ignore[method-assign]
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        d._pending[(id(old_server_ws), "r1")] = fut
        new = await _open(c, "w1")
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        await new.send_str(json.dumps({"type": "heartbeat", "calls": ["c-1"]}))
        await _until(
            lambda: "c-1" in d.registry.workers["w1"].calls
        )  # applied while the old socket is still open
        assert fut.done() and isinstance(fut.exception(), ConnectionError)  # place() reads this as "error"
        hang.set()


def _small_roster(max_capacity: int = 4) -> Roster:
    digest = hashlib.sha256(worker_key_for("w1").encode()).hexdigest()
    return Roster([RosterEntry("w1", digest, "ws://w1/e", ("support",), max_capacity)])


BAD_LISTS: list[Any] = [
    ["c"] * 5,  # more than max_capacity (4) plus no reservations
    [1, 2],
    [""],
    ["x" * 65],
    "abc",
    [["nested"]],
    [None],
]


@pytest.mark.parametrize("bad", BAD_LISTS)
@pytest.mark.parametrize("field", ["calls", "reserved"])
async def test_a_register_with_a_bad_calls_or_reserved_list_is_closed_with_1008(bad: Any, field: str) -> None:
    d = Dispatcher(PLACE_KEY, _small_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _open(c, "w1", **{field: bad})
        assert await _close_code(ws) == WSCloseCode.POLICY_VIOLATION
        assert d.registry.workers == {}


@pytest.mark.parametrize("bad", BAD_LISTS)
async def test_a_heartbeat_with_a_bad_calls_list_is_closed_with_1008_and_changes_nothing(bad: Any) -> None:
    d = Dispatcher(PLACE_KEY, _small_roster())
    async with TestClient(TestServer(d.app())) as c:
        ws = await _open(c, "w1", calls=["ok-1"])
        await _until(lambda: "w1" in d.registry.workers)
        await ws.send_str(json.dumps({"type": "heartbeat", "calls": bad}))
        assert await _close_code(ws) == WSCloseCode.POLICY_VIOLATION
        assert d.registry.workers["w1"].calls == {"ok-1"}


async def test_the_list_bound_is_max_capacity_plus_the_reservations_the_dispatcher_holds_for_that_worker() -> (
    None
):
    d = Dispatcher(PLACE_KEY, _small_roster(4))
    async with TestClient(TestServer(d.app())) as c:
        ws = await _open(c, "w1", calls=["a", "b", "c", "d"])  # exactly max_capacity: fine
        await _until(lambda: "w1" in d.registry.workers)
        d.registry.reserve("r-1", "w1", "support", "t", id(d._sockets["w1"]))
        d.registry.reserve("r-2", "w1", "support", "t", id(d._sockets["w1"]))
        await ws.send_str(json.dumps({"type": "heartbeat", "calls": ["a", "b", "c", "d", "e", "f"]}))  # 4 + 2
        await _until(lambda: len(d.registry.workers["w1"].calls) == 6)
        assert not ws.closed


async def test_a_moved_reservation_keeps_its_expiry_so_a_takeover_does_not_extend_its_life() -> None:
    clock = FakeClock()
    d = Dispatcher(PLACE_KEY, open_roster("w1"), clock=clock)
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        r = d.registry.reserve("kept", "w1", "support", "t", id(d._sockets["w1"]))
        await clock.advance(3)
        await _open(c, "w1", reserved=["kept"])
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        assert d.registry.reservations["kept"].expires_at == r.expires_at


async def test_a_clamped_capacity_is_logged_once_per_register_and_a_normal_one_is_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    d = Dispatcher(PLACE_KEY, _small_roster(4))
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1", capacity=4)
        await _until(lambda: "w1" in d.registry.workers)
        assert "register_clamped" not in caplog.text
        await _open(c, "w1", capacity=50)
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
    lines = [r.getMessage() for r in caplog.records if "register_clamped" in r.getMessage()]
    assert (
        len(lines) == 1
        and '"asked":50' in lines[0].replace(" ", "")
        and '"allowed":4' in lines[0].replace(" ", "")
    )


async def test_takeovers_are_counted_every_time_but_logged_at_most_every_ten_seconds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    clock = FakeClock()
    d = Dispatcher(PLACE_KEY, open_roster("w1"), clock=clock)
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        for n in (2, 3, 4):
            await _open(c, "w1")
            await _until(lambda n=n: d.registry.workers["w1"].epoch == n)
        assert "fsva_dispatcher_worker_replaced_total 3" in d.metrics.registry.render()
        assert sum("worker_replaced" in r.getMessage() for r in caplog.records) == 1
        await clock.advance(11)
        await _open(c, "w1")
        await _until(lambda: d.registry.workers["w1"].epoch == 5)
        assert sum("worker_replaced" in r.getMessage() for r in caplog.records) == 2


async def test_a_failing_background_close_is_retrieved_and_the_task_set_empties() -> None:
    loop = asyncio.get_running_loop()
    unretrieved: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _l, ctx: unretrieved.append(ctx))
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)

        async def boom(**_: Any) -> bool:
            raise RuntimeError("close failed")

        d._sockets["w1"].close = boom  # type: ignore[method-assign]
        await _open(c, "w1")
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        await _until(lambda: not d._closing)
        gc.collect()
        await asyncio.sleep(0)
    assert unretrieved == []


async def test_close_tasks_still_running_at_shutdown_are_cancelled() -> None:
    d = _d()
    seen: list[asyncio.Task[None]] = []
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")
        await _until(lambda: "w1" in d.registry.workers)
        hang = asyncio.Event()

        async def mute(**_: Any) -> bool:
            await hang.wait()
            return True

        d._sockets["w1"].close = mute  # type: ignore[method-assign]
        await _open(c, "w1")
        await _until(lambda: bool(d._closing))
        seen.extend(d._closing)
    await asyncio.sleep(0)
    assert seen and all(t.done() for t in seen)


async def test_a_heartbeat_without_calls_is_refused_not_read_as_an_empty_list() -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        ws = await _open(c, "w1", calls=["c-1"])
        await _until(lambda: "w1" in d.registry.workers)
        await ws.send_str(json.dumps({"type": "heartbeat"}))
        assert await _close_code(ws) == WSCloseCode.POLICY_VIOLATION
        assert d.registry.workers["w1"].calls == {"c-1"}


@pytest.mark.parametrize("bad", ["support", [1], [""], ["x" * 65], ["a"] * 40])
async def test_a_register_with_a_bad_agents_list_is_refused(bad: Any) -> None:
    d = _d()
    async with TestClient(TestServer(d.app())) as c:
        ws = await _open(c, "w1", agents=bad)
        assert await _close_code(ws) == WSCloseCode.POLICY_VIOLATION
        assert d.registry.workers == {}


async def test_a_placement_racing_a_takeover_on_one_worker_fails_once_to_the_fallback() -> None:
    d = Dispatcher(PLACE_KEY, open_roster("w1"))
    async with TestClient(TestServer(d.app())) as c:
        await _open(c, "w1")  # never answers a reserve
        await _until(lambda: "w1" in d.registry.workers)
        placing = asyncio.create_task(d.place("call-1", "support", set()))
        await _until(lambda: bool(d._pending))
        await _open(c, "w1")  # a restart takes the id over while the reserve is out
        await _until(lambda: d.registry.workers["w1"].epoch == 2)
        assert await asyncio.wait_for(placing, 2) is None
        assert d.registry.reservations == {}
