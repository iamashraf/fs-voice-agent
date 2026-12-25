"""Fake mode end to end over a real socket: scripted STT and LLM, tone TTS, real session code."""

from __future__ import annotations

from collections.abc import AsyncIterator

import numpy as np
import pytest
from aiohttp.test_utils import TestServer
from earshot_client import EarshotClient
from test_worker_dispatcher import _wait

from fsva.clock import RealClock
from fsva.providers.fakes import DEMO_CALLER_LINES, RuleLlm
from fsva.worker.factory import scripted_providers
from fsva.worker.worker import Worker, WorkerConfig

TONE = (np.sin(np.arange(8000 * 12 // 10) * 0.25) * 6000).astype("<i2").tobytes()  # 1.2 s


@pytest.fixture
async def served() -> AsyncIterator[tuple[Worker, TestServer]]:
    worker = Worker(WorkerConfig(static_token="tok"), scripted_providers(RealClock()))
    server = TestServer(worker.app())
    await server.start_server()
    yield worker, server
    await server.close()


async def test_a_tone_gets_the_scripted_answer_and_the_caller_hears_it(
    served: tuple[Worker, TestServer],
) -> None:
    worker, server = served
    c = EarshotClient(str(server.make_url("/earshot")), "call-f", "tok")
    assert await c.connect()
    await _wait(lambda: "call-f" in worker.calls and c.played_ms >= 900)  # greeting heard
    heard_before = c.played_ms
    c.say(TONE)
    session = worker.calls["call-f"].session
    await _wait(lambda: len(session.history) >= 3 and c.played_ms > heard_before + 3000, limit_s=10)
    users = [m.content for m in session.history if m.role == "user"]
    assert users == [DEMO_CALLER_LINES[0]]
    assert session.history[2].content.startswith(RuleLlm.SATURDAY.split(".")[0])
    await c.stop()
