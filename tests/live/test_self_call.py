"""Live self-call through a real FreeSWITCH + mod_earshot (deselected by default: pytest -m live).

Needs the container from freeswitch/README.md (started with FSVA_EXT_IP=auto), Ollama, macOS say,
and the root .env values shared with the container: FSVA_WORKER_TOKEN, FSVA_ESL_PASSWORD and
FSVA_DISPATCHER_KEY. The test WAVs are made with say and copied in. Each test runs a worker
in-process on 127.0.0.1:8765 with local models and makes FreeSWITCH call itself: leg A
(extension 9000) plays a WAV as the caller, leg B (extension 5001) is the agent.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
import wave
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from aiohttp import web

from fsva.dispatcher.server import Dispatcher
from fsva.metrics.log import setup_logging
from fsva.session.session import SessionSettings
from fsva.testing import TEST_WORKER_KEY, open_roster
from fsva.worker.control import ControlClient
from fsva.worker.factory import local_providers
from fsva.worker.worker import Worker, WorkerConfig

pytestmark = pytest.mark.live
CONTAINER = os.environ.get("FSVA_LIVE_CONTAINER", "fsva-c1-freeswitch")
SOUNDS = "/usr/local/freeswitch/sounds/fsva"
WAVS = {
    "question.wav": "What time do you open on Saturday?",
    "person.wav": "Can I talk to a person please?",
    # A question, 3.5 s of silence while the agent answers, then a second request that barges in.
    "barge.wav": "What time do you open on Saturday? [[slnc 3500]] Actually, what about Sunday?",
}


def fs_cli(command: str) -> str:
    pw = os.environ["FSVA_ESL_PASSWORD"]
    out = subprocess.run(
        ["podman", "exec", CONTAINER, "fs_cli", "-p", pw, "-x", command],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return out.stdout.strip()


def podman_logs() -> str:
    out = subprocess.run(
        ["podman", "logs", "--tail", "200", CONTAINER], capture_output=True, text=True, timeout=15
    )
    return out.stdout + out.stderr


def call_agent(wav: str, ext: str = "5001") -> None:
    ip = fs_cli("global_getvar local_ip_v4")
    out = fs_cli(
        f"originate {{origination_caller_id_number=9000,fsva_test_wav={SOUNDS}/{wav}}}"
        f"sofia/fsva/{ext}@{ip}:5080 9000 XML fsva_test"
    )
    assert out.startswith("+OK"), out


@pytest.fixture(scope="module", autouse=True)
def container_ready(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Fail fast on a misconfigured container, then copy freshly made test WAVs into it."""
    ext, ip = fs_cli("global_getvar fsva_ext_ip"), fs_cli("global_getvar local_ip_v4")
    if ext not in ("auto", ip):
        # A self-call comes from the container's own IP, which freeswitch.xml treats as outside,
        # so FreeSWITCH would advertise ext-rtp-ip and the legs would never exchange media.
        pytest.fail(f"{CONTAINER} has FSVA_EXT_IP={ext}; start it with -e FSVA_EXT_IP=auto")
    if not shutil.which("say"):
        pytest.skip("needs macOS say to make the test WAVs")
    out = tmp_path_factory.mktemp("wavs")
    subprocess.run(["podman", "exec", "-u", "0", CONTAINER, "mkdir", "-p", SOUNDS], check=True, timeout=15)
    for name, text in WAVS.items():
        path = out / name
        subprocess.run(
            ["say", "-o", str(path), "--file-format=WAVE", "--data-format=LEI16@8000", text],
            check=True,
            timeout=30,
        )
        subprocess.run(["podman", "cp", str(path), f"{CONTAINER}:{SOUNDS}/{name}"], check=True, timeout=15)
    assert wav_seconds(out / "barge.wav") > 6.0, "say ignored [[slnc]]: barge.wav has no gap"


def wav_seconds(path: Path) -> float:
    with wave.open(str(path)) as w:
        return float(w.getnframes() / w.getframerate())


@pytest.fixture
async def worker() -> AsyncIterator[Worker]:
    setup_logging(os.environ.get("FSVA_LOG_FILE"))
    w = Worker(
        WorkerConfig(static_token=os.environ["FSVA_WORKER_TOKEN"], capacity=2),
        local_providers(dict(os.environ)),
        settings=SessionSettings(),
    )
    runner = web.AppRunner(w.app())
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8765).start()
    yield w
    fs_cli("hupall NORMAL_CLEARING")
    await asyncio.sleep(1.0)
    await runner.cleanup()


async def test_self_call_agent_hears_and_answers(worker: Worker) -> None:
    call_agent("question.wav")
    session = None
    for _ in range(300):  # 30 s
        await asyncio.sleep(0.1)
        if session is None and worker.calls:
            session = next(iter(worker.calls.values())).session
        h = session.history if session else []
        if any(m.role == "user" for m in h) and h[-1].role == "assistant":
            break
    assert session is not None, "FreeSWITCH never connected to the worker"
    history = [(m.role, m.content) for m in session.history]
    print(history)
    users = [c for r, c in history if r == "user"]
    assert users and "saturday" in users[0].lower(), history
    assert history[-1][0] == "assistant"


async def test_self_call_transfer_reaches_the_handoff_extension(worker: Worker) -> None:
    ended: list[tuple[str, str]] = []

    async def on_end(uuid: str, reason: str, summary: object) -> None:
        ended.append((uuid, reason))

    worker.on_call_ended = on_end
    call_agent("person.wav")
    for _ in range(300):
        await asyncio.sleep(0.1)
        if ended:
            break
    assert ended, "the agent call did not end"
    uuid, reason = ended[0]
    print(ended, fs_cli(f"uuid_getvar {uuid} destination_number"))
    assert reason == "transferred"
    assert fs_cli(f"uuid_getvar {uuid} fsva_state") == "handed_off"
    assert fs_cli(f"uuid_getvar {uuid} destination_number") == "dest_support"


async def test_dispatcher_mode_places_the_call_through_lua_and_mod_curl() -> None:
    """Ext 5000: fsva_place.lua POSTs /v1/calls via mod_curl, gets a token, starts the stream."""
    setup_logging(os.environ.get("FSVA_LOG_FILE"))
    key = os.environ["FSVA_DISPATCHER_KEY"]
    d = Dispatcher(key, open_roster())
    d_runner = web.AppRunner(d.app())
    await d_runner.setup()
    await web.TCPSite(d_runner, "127.0.0.1", 8780).start()
    w = Worker(WorkerConfig(worker_id="w-live", capacity=1), local_providers(dict(os.environ)))
    w_runner = web.AppRunner(w.app())
    await w_runner.setup()
    await web.TCPSite(w_runner, "127.0.0.1", 8765).start()
    ctl = ControlClient(w, "http://127.0.0.1:8780/v1/workers", TEST_WORKER_KEY)
    control = asyncio.create_task(ctl.run())
    try:
        await asyncio.wait_for(ctl.registered.wait(), 5)
        call_agent("question.wav", ext="5000")
        session = None
        for _ in range(300):
            await asyncio.sleep(0.1)
            if session is None and w.calls:
                session = next(iter(w.calls.values())).session
            h = session.history if session else []
            if any(m.role == "user" for m in h) and h[-1].role == "assistant":
                break
        assert session is not None, "the dispatcher never placed the call on the worker"
        history = [(m.role, m.content) for m in session.history]
        print(history)
        assert any(r == "user" and "saturday" in c.lower() for r, c in history), history
        uuid = next(iter(w.calls))
        assert fs_cli(f"uuid_getvar {uuid} fsva_state") == "connected"
    finally:
        fs_cli("hupall NORMAL_CLEARING")
        await asyncio.sleep(1.0)
        control.cancel()
        await w_runner.cleanup()
        await d_runner.cleanup()


async def test_worker_death_sends_the_caller_to_fallback() -> None:
    """Worker gone for good: mod_earshot gives up, fsva_on_error.lua moves the call to fallback."""
    setup_logging(os.environ.get("FSVA_LOG_FILE"))
    w = Worker(
        WorkerConfig(static_token=os.environ["FSVA_WORKER_TOKEN"], capacity=1),
        local_providers(dict(os.environ)),
    )
    runner = web.AppRunner(w.app())
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8765).start()
    try:
        call_agent("question.wav")
        for _ in range(100):
            await asyncio.sleep(0.1)
            if w.calls:
                break
        uuid = next(iter(w.calls))
        await asyncio.sleep(1.0)
        await runner.cleanup()  # worker dies; nothing listens on 8765 any more
        state = ""
        for _ in range(150):  # reconnect_deadline=3 s, then the hook runs
            await asyncio.sleep(0.1)
            state = fs_cli(f"uuid_getvar {uuid} destination_number")
            if state == "dest_fallback" or state.startswith("-ERR"):
                break
        logs = podman_logs()
        assert f"fsva_on_error {uuid} agent gave up, to fallback" in logs
    finally:
        fs_cli("hupall NORMAL_CLEARING")


async def test_barge_in_clears_real_playout_and_trims_heard_text(worker: Worker) -> None:
    """barge.wav: a question, 3.5 s of silence (the agent is answering), then a second request."""
    ended: list[tuple[str, str]] = []

    async def on_end(uuid: str, reason: str, summary: object) -> None:
        ended.append((uuid, reason))

    worker.on_call_ended = on_end
    call_agent("barge.wav")
    session = None
    for _ in range(400):
        await asyncio.sleep(0.1)
        if session is None and worker.calls:
            session = next(iter(worker.calls.values())).session
        if ended:
            break
    assert session is not None
    history = [(m.role, m.content) for m in session.history]
    print(history, ended)
    assert any(r == "assistant" and c.endswith("[interrupted]") for r, c in history), history


async def test_dispatcher_down_sends_the_caller_to_fallback_fast() -> None:
    """Scenario 8: nothing listens on the dispatcher port; ext 5000 must reach fallback in < 3 s."""
    start = time.monotonic()
    call_agent("question.wav", ext="5000")
    try:
        while time.monotonic() - start < 3.0:
            logs = podman_logs()
            if "fsva_place" in logs and "fallback: attempt 1" in logs.split("fsva_agent_dispatched")[-1]:
                break
            await asyncio.sleep(0.1)
        elapsed = time.monotonic() - start
        assert "->dest_fallback" in podman_logs().split("fsva_agent_dispatched")[-1]
        assert elapsed < 3.0, elapsed
    finally:
        fs_cli("hupall NORMAL_CLEARING")
