"""Live check without FreeSWITCH: a real worker with local models, driven over a real WebSocket
by a mod_earshot stand-in that speaks a 'say' recording as the caller.

FSVA_KOKORO_MODEL=... FSVA_KOKORO_VOICES=... uv run --extra local python scripts/live_worker_smoke.py
Writes logs/smoke_heard.wav (what the caller heard) and logs/smoke.jsonl (JSON logs).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from aiohttp.test_utils import TestServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests", "integration"))
from earshot_client import EarshotClient

from fsva.metrics.log import setup_logging
from fsva.metrics.report import report
from fsva.worker.factory import local_providers
from fsva.worker.worker import Worker, WorkerConfig


def say(text: str) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "q.wav")
        subprocess.run(["say", "-o", p, "--data-format=LEI16@8000", text], check=True)
        with wave.open(p) as w:
            return w.readframes(w.getnframes())


async def main() -> None:
    os.makedirs("logs", exist_ok=True)
    setup_logging("logs/smoke.jsonl")
    worker = Worker(WorkerConfig(static_token="smoke", capacity=1), local_providers(dict(os.environ)))
    server = TestServer(worker.app())
    await server.start_server()
    client = EarshotClient(str(server.make_url("/earshot")), "smoke-call", "smoke")
    assert await client.connect()
    await asyncio.sleep(4.0)  # greeting
    session = worker.calls["smoke-call"].session
    for question in ("What are your opening hours on Saturday?", "Can I talk to a person please?"):
        users = sum(m.role == "user" for m in session.history)
        client.say(say(question))
        for _ in range(200):
            await asyncio.sleep(0.1)
            h = session.history
            done = sum(m.role == "user" for m in h) > users and h[-1].role == "assistant"
            if "smoke-call" not in worker.calls or (done and session.state.value == "listening"):
                break
        await asyncio.sleep(0.5)
    hist = session.history
    print(json.dumps([{"role": m.role, "content": m.content} for m in hist], indent=1))
    print("commands sent to the module:", client.commands)
    with wave.open("logs/smoke_heard.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(client.heard))
    await client.stop()
    await asyncio.sleep(0.5)
    await server.close()


if __name__ == "__main__":
    asyncio.run(main())
    print(json.dumps(report(Path("logs/smoke.jsonl").read_text().splitlines()), indent=1))
