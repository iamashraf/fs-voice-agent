"""Control client: malformed reserve, backoff with jitter, heartbeat."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest

from fsva.clock import FakeClock
from fsva.worker import control as control_mod
from fsva.worker.control import ControlClient
from fsva.worker.factory import fake_providers
from fsva.worker.worker import Worker, WorkerConfig


def _client(**kw: Any) -> ControlClient:
    clock = FakeClock()
    w = Worker(WorkerConfig(static_token="tok"), fake_providers(clock), clock=clock)
    return ControlClient(w, "ws://127.0.0.1:1/v1/workers", "k", **kw)


class _Stop(Exception):
    pass


def _failing_connect(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def ws_connect(self: object, url: str, **kw: Any) -> object:
        seen.append(kw)
        raise aiohttp.ClientError("down")

    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", ws_connect)
    return seen


async def test_reconnect_backs_off_exponentially_capped_at_15s(monkeypatch: pytest.MonkeyPatch) -> None:
    _failing_connect(monkeypatch)
    delays: list[float] = []

    async def sleep(s: float) -> None:
        delays.append(s)
        if len(delays) == 7:
            raise _Stop

    c = _client(retry_s=1.0, sleep=sleep, jitter=lambda: 1.0)
    with pytest.raises(_Stop):
        await c.run()
    assert delays == [1, 2, 4, 8, 15, 15, 15]


async def test_jitter_only_shortens_the_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    _failing_connect(monkeypatch)
    delays: list[float] = []

    async def sleep(s: float) -> None:
        delays.append(s)
        if len(delays) == 3:
            raise _Stop

    c = _client(retry_s=1.0, sleep=sleep, jitter=lambda: 0.0)
    with pytest.raises(_Stop):
        await c.run()
    assert delays == [0.5, 1.0, 2.0]


async def test_heartbeat_is_passed_to_ws_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _failing_connect(monkeypatch)

    async def sleep(s: float) -> None:
        raise _Stop

    with pytest.raises(_Stop):
        await _client(heartbeat_s=2.0, sleep=sleep).run()
    assert seen[0]["heartbeat"] == 2.0


async def test_malformed_reserve_is_refused_and_the_connection_kept() -> None:
    c = _client()
    sent: list[dict[str, Any]] = []

    async def send(obj: dict[str, Any]) -> None:
        sent.append(obj)

    c._send = send  # type: ignore[method-assign]
    await c._on_message({"type": "reserve", "req_id": "r1"})
    await c._on_message({"type": "reserve", "req_id": "r2", "call_uuid": "u", "agent": "support"})
    await c._on_message(["not", "a", "dict"])
    assert [(m["type"], m["req_id"]) for m in sent] == [("refused", "r1"), ("refused", "r2")]
    await c._on_message(
        {"type": "reserve", "req_id": "r3", "call_uuid": "u", "agent": "support", "token": "t"}
    )
    assert sent[-1]["type"] == "reserved"


def test_key_header_lives_in_a_shared_module_and_the_old_name_still_imports() -> None:
    from fsva.dispatcher import auth, server

    assert server.KEY_HEADER is auth.KEY_HEADER is control_mod.KEY_HEADER
