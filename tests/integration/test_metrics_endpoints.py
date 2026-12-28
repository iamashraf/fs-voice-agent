"""GET /metrics on the worker and the dispatcher, scraped after real traffic."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator

import aiohttp
import numpy as np
import pytest
from aiohttp.test_utils import TestServer
from earshot_client import EarshotClient
from test_worker_dispatcher import KEY, _post, _wait, _worker_with_control

from fsva.clock import RealClock
from fsva.dispatcher.server import Dispatcher
from fsva.providers.fakes import DEMO_CALLER_LINES, RuleLlm
from fsva.testing import open_roster
from fsva.worker.factory import scripted_providers
from fsva.worker.worker import Worker, WorkerConfig

TONE = (np.sin(np.arange(8000 * 12 // 10) * 0.25) * 6000).astype("<i2").tobytes()
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


async def _scrape(server: TestServer) -> tuple[str, str]:
    async with aiohttp.ClientSession() as http, http.get(server.make_url("/metrics")) as r:
        assert r.status == 200
        return r.headers["Content-Type"], await r.text()


@pytest.fixture
async def worker_server() -> AsyncIterator[tuple[Worker, TestServer]]:
    w = Worker(WorkerConfig(static_token="tok", capacity=5), scripted_providers(RealClock()))
    server = TestServer(w.app())
    await server.start_server()
    yield w, server
    await server.close()


async def test_worker_metrics_after_a_call_have_no_ids_or_transcript_text(
    worker_server: tuple[Worker, TestServer],
) -> None:
    worker, server = worker_server
    call_id = "6f1c2d3e-1111-4222-8333-944455556666"
    c = EarshotClient(str(server.make_url("/earshot")), call_id, "tok")
    assert await c.connect()
    await _wait(lambda: call_id in worker.calls and c.played_ms >= 900)
    heard = c.played_ms
    c.say(TONE)
    session = worker.calls[call_id].session
    await _wait(lambda: len(session.history) >= 3 and c.played_ms > heard + 3000, limit_s=10)
    ctype, during = await _scrape(server)
    assert ctype.startswith("text/plain; version=0.0.4")
    assert "fsva_worker_calls_active 1" in during and "fsva_worker_capacity 5" in during
    await c.stop()
    await _wait(lambda: not worker.calls)
    await asyncio.sleep(0.1)
    _, body = await _scrape(server)
    assert 'fsva_calls_total{outcome="completed"} 1' in body
    assert re.search(r'fsva_turns_total\{outcome="completed"\} [1-9]', body)  # greeting and the answer
    assert 'fsva_turn_stage_seconds_count{stage="stt_final"}' in body
    assert call_id not in body and not UUID.search(body)
    for text in (
        DEMO_CALLER_LINES[0],
        RuleLlm.SATURDAY.split(".")[0],
        "Hi, this is the automated assistant for Acme. Calls may be monitored or analyzed",
    ):
        assert text not in body
    assert not re.search(r'="[^"]*\d{4,}[^"]*"', body)  # no label value carries a long number


async def test_dispatcher_metrics_count_placements_workers_and_expiry() -> None:
    d = Dispatcher(KEY, open_roster(), reservation_ttl_s=0.2)
    server = TestServer(d.app())
    await server.start_server()
    try:
        _, _, task = await _worker_with_control(server, "w1", capacity=1, ttl=0.2)
        calls = str(server.make_url("/v1/calls"))
        assert (await _post(calls, {"call_uuid": "a-1", "agent": "support"}))[0] == 200
        assert (await _post(calls, {"call_uuid": "b-1", "agent": "support"}))[0] == 503
        _, body = await _scrape(server)
        assert 'fsva_dispatcher_placements_total{outcome="ok"} 1' in body
        assert 'fsva_dispatcher_placements_total{outcome="no_capacity"} 1' in body
        assert 'fsva_dispatcher_workers{state="healthy"} 1' in body
        await asyncio.sleep(0.3)
        _, body = await _scrape(server)
        assert "fsva_dispatcher_reservation_expired_total 1" in body
        assert "a-1" not in body and "w1" not in body
        task.cancel()
    finally:
        await server.close()


async def test_dispatcher_counts_a_refusal_then_a_retry() -> None:
    d = Dispatcher(KEY, open_roster())
    server = TestServer(d.app())
    await server.start_server()
    try:
        w1, _, t1 = await _worker_with_control(server, "w1", capacity=1)
        w2, _, t2 = await _worker_with_control(server, "w2", capacity=1)
        w1.draining = True  # refuses reserve while the dispatcher still thinks it is healthy
        w2.draining = False
        calls = str(server.make_url("/v1/calls"))
        assert (await _post(calls, {"call_uuid": "c-1", "agent": "support"}))[0] == 200
        _, body = await _scrape(server)
        assert 'fsva_dispatcher_placements_total{outcome="ok"} 1' in body
        assert "fsva_dispatcher_retries_total" in body
        t1.cancel()
        t2.cancel()
    finally:
        await server.close()
