"""A worker that is closed with 4001 (another process took its id) backs off, so two processes that share
one key do not fight in a loop. It also tells the dispatcher which reservations it still holds."""

from __future__ import annotations

import asyncio
import json
from itertools import pairwise
from typing import Any

from aiohttp import WSCloseCode, web
from aiohttp.test_utils import TestServer

from fsva.clock import RealClock
from fsva.dispatcher.server import REPLACED_CLOSE_CODE
from fsva.worker.control import REPLACED_MAX_BACKOFF_S, ControlClient
from fsva.worker.factory import fake_providers
from fsva.worker.worker import Worker, WorkerConfig


async def _serve(close_code: int, seen: list[dict[str, Any]]) -> TestServer:
    async def handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            seen.append(json.loads(msg.data))
            await ws.close(code=close_code)
            break
        return ws

    app = web.Application()
    app.router.add_get("/v1/workers", handler)
    server = TestServer(app)
    await server.start_server()
    return server


async def _delays(close_code: int, rounds: int) -> list[float]:
    seen: list[dict[str, Any]] = []
    server = await _serve(close_code, seen)
    delays: list[float] = []

    async def sleep(s: float) -> None:
        delays.append(s)
        if len(delays) >= rounds:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    w = Worker(WorkerConfig(worker_id="w1", public_url="ws://w1/e"), fake_providers(RealClock()))
    ctl = ControlClient(
        w, str(server.make_url("/v1/workers")), "k" * 32, retry_s=1.0, sleep=sleep, jitter=lambda: 1.0
    )
    try:
        await ctl.run()
    except asyncio.CancelledError:
        pass
    finally:
        await server.close()
    return delays


async def test_a_worker_closed_with_4001_backs_off_longer_and_stops_at_30_seconds() -> None:
    replaced = await _delays(REPLACED_CLOSE_CODE, 9)
    normal = await _delays(WSCloseCode.GOING_AWAY, 9)
    assert max(normal) <= 15.0  # the ordinary cap
    assert replaced[0] >= 5.0  # the first retry is already slow
    assert max(replaced) == REPLACED_MAX_BACKOFF_S == 30.0
    assert all(b >= a for a, b in pairwise(replaced))


async def test_the_register_lists_the_reservations_the_worker_holds() -> None:
    seen: list[dict[str, Any]] = []
    server = await _serve(WSCloseCode.GOING_AWAY, seen)
    w = Worker(WorkerConfig(worker_id="w1", public_url="ws://w1/e"), fake_providers(RealClock()))
    assert w.reserve("c-1", "support", "tok") is None
    ctl = ControlClient(w, str(server.make_url("/v1/workers")), "k" * 32, retry_s=0.01)
    task = asyncio.create_task(ctl.run())
    for _ in range(200):
        if seen:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    await server.close()
    assert seen and seen[0]["type"] == "register"
    assert seen[0]["reserved"] == ["c-1"] and seen[0]["calls"] == []
