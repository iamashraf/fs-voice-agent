"""Two keys, two doors. The FreeSWITCH key places calls and nothing else. A worker key (one per worker, kept
as a hash in the roster) opens the worker control socket and nothing else."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from fsva.clock import FakeClock
from fsva.dispatcher import main as dispatcher_main
from fsva.dispatcher.auth import KEY_HEADER
from fsva.dispatcher.main import load_roster
from fsva.dispatcher.server import Dispatcher
from fsva.testing import TEST_WORKER_KEY, open_roster
from fsva.worker.main import worker_key

PLACE_KEY = "place-key-" + "p" * 30
REGISTER = {
    "type": "register",
    "worker_id": "w1",
    "address": "ws://w1/e",
    "agents": ["support"],
    "capacity": 1,
}


def _dispatcher() -> Dispatcher:
    return Dispatcher(PLACE_KEY, open_roster())


async def _post(c: TestClient[Any, Any], key: str) -> int:
    r = await c.post("/v1/calls", data=json.dumps({"call_uuid": "u1"}), headers={KEY_HEADER: key})
    return r.status


async def test_the_worker_key_does_not_open_the_call_endpoint() -> None:
    async with TestClient(TestServer(_dispatcher().app())) as c:
        assert await _post(c, TEST_WORKER_KEY) == 401
        assert await _post(c, "") == 401
        assert await _post(c, PLACE_KEY) == 503  # authorized: no worker is registered, so busy


async def test_the_freeswitch_key_does_not_open_the_worker_socket() -> None:
    d = _dispatcher()
    async with TestClient(TestServer(d.app())) as c:
        assert (await c.get("/v1/workers", headers={KEY_HEADER: PLACE_KEY})).status == 401
        assert (await c.get("/v1/workers")).status == 401
        assert d.registry.workers == {}


async def test_a_roster_key_opens_the_worker_socket() -> None:
    d = _dispatcher()
    async with TestClient(TestServer(d.app())) as c:
        ws = await c.ws_connect("/v1/workers", headers={KEY_HEADER: TEST_WORKER_KEY})
        await ws.send_str(json.dumps(REGISTER))
        for _ in range(100):
            if "w1" in d.registry.workers:
                break
            await asyncio.sleep(0.01)  # the server handles the register message on its own task
        assert "w1" in d.registry.workers


async def test_a_refused_worker_key_is_counted_with_no_label_the_client_chose() -> None:
    d = _dispatcher()
    async with TestClient(TestServer(d.app())) as c:
        for key in ("x" * 40, "y" * 40, PLACE_KEY):
            assert (await c.get("/v1/workers", headers={KEY_HEADER: key})).status == 401
    lines = [
        ln
        for ln in d.metrics.registry.render().splitlines()
        if ln.startswith("fsva_dispatcher_worker_auth_refused_total")
    ]
    assert lines == ["fsva_dispatcher_worker_auth_refused_total 3"]


def test_the_dispatcher_refuses_to_start_without_a_roster(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match=r"roster is not a file: run scripts/init_env\.sh"):
        load_roster({})
    with pytest.raises(SystemExit, match="roster is not a file"):
        load_roster({"FSVA_WORKER_ROSTER": str(tmp_path / "nope.json")})
    good = tmp_path / "r.json"
    entry = {"worker_id": "w", "key_sha256": "0" * 64, "address": "ws://w/e", "agents": ["support"]}
    good.write_text(json.dumps({"workers": [{**entry, "max_capacity": 1}]}))
    assert load_roster({"FSVA_WORKER_ROSTER": str(good)}).match("anything") is None


def test_a_dispatcher_key_that_is_also_a_worker_key_stops_the_start() -> None:
    with pytest.raises(ValueError, match="also a worker key"):
        Dispatcher(TEST_WORKER_KEY, open_roster())
    with pytest.raises(SystemExit, match="also a worker key"):
        dispatcher_main.check_keys({"FSVA_DISPATCHER_KEY": TEST_WORKER_KEY}, open_roster())


@pytest.mark.parametrize(
    "bad", ['"' + "k" * 40 + '"', "k" * 20 + " " + "k" * 20, "k" * 39 + "\r", "k" * 39 + "/"]
)
def test_a_worker_key_with_characters_the_env_example_forbids_is_refused(bad: str) -> None:
    with pytest.raises(SystemExit, match="FSVA_WORKER_KEY"):
        worker_key({"FSVA_WORKER_KEY": bad})


async def test_refused_worker_keys_log_one_line_with_the_remote_address_at_most_every_ten_seconds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    d = Dispatcher(PLACE_KEY, open_roster(), clock=clock)
    caplog.set_level("INFO")
    async with TestClient(TestServer(d.app())) as c:
        for _ in range(3):
            assert (await c.get("/v1/workers", headers={KEY_HEADER: "x" * 40})).status == 401
        lines = [r.getMessage() for r in caplog.records if "worker_auth_refused" in r.getMessage()]
        assert len(lines) == 1 and '"remote":"127.0.0.1"' in lines[0].replace(" ", "")
        assert "x" * 40 not in caplog.text  # the key itself is never logged
        await clock.advance(11)
        await c.get("/v1/workers", headers={KEY_HEADER: "y" * 40})
        lines = [r.getMessage() for r in caplog.records if "worker_auth_refused" in r.getMessage()]
        assert len(lines) == 2


def test_a_worker_needs_its_own_long_key_to_start() -> None:
    assert worker_key({"FSVA_WORKER_KEY": "k" * 32}) == "k" * 32
    for env in ({}, {"FSVA_WORKER_KEY": ""}, {"FSVA_WORKER_KEY": "k" * 31}):
        with pytest.raises(SystemExit, match=r"FSVA_WORKER_KEY.*A-Z a-z 0-9 \. _ ~ -"):
            worker_key(env)
    # The FreeSWITCH key is not a fallback: a worker never reads it.
    with pytest.raises(SystemExit):
        worker_key({"FSVA_DISPATCHER_KEY": "d" * 48})
