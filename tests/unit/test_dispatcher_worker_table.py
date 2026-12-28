"""The dispatcher's worker table: one shared key opens the control socket, so a worker must not be able to
overwrite, answer for or end the calls of another worker. Real aiohttp server, fake clock."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp
import pytest
from aiohttp import WSCloseCode
from aiohttp.test_utils import TestClient, TestServer

from fsva.dispatcher.auth import KEY_HEADER
from fsva.dispatcher.server import Dispatcher

KEY = "k"


async def _connect(c: TestClient[Any, Any], worker_id: str, **fields: Any) -> aiohttp.ClientWebSocketResponse:
    ws = await c.ws_connect("/v1/workers", headers={KEY_HEADER: KEY})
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


@pytest.mark.parametrize("capacity", [0, -1, 257, 10**9, "many", None, 1.5, True])
async def test_a_register_with_a_capacity_outside_1_to_256_is_refused(capacity: object) -> None:
    d = Dispatcher(KEY)
    async with TestClient(TestServer(d.app())) as c:
        ws = await _connect(c, "w1", capacity=capacity)
        assert await _closed_with(ws) in (WSCloseCode.POLICY_VIOLATION, WSCloseCode.UNSUPPORTED_DATA)
        assert "w1" not in d.registry.workers


@pytest.mark.parametrize("capacity", [1, 8, 256])
async def test_a_register_with_a_capacity_inside_the_range_is_kept(capacity: int) -> None:
    d = Dispatcher(KEY)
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
