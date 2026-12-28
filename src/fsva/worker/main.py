"""fsva-worker: run one worker process. Config from env; see .env.example.

Without FSVA_DISPATCHER_URL it runs in no-dispatcher mode: the dialplan points straight
at this worker and FSVA_WORKER_TOKEN is the shared token.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import signal
import socket
from collections.abc import Mapping
from dataclasses import replace

from aiohttp import web

from fsva.agents import load_agent
from fsva.clock import RealClock
from fsva.metrics.log import setup_logging
from fsva.registry import load_plugins
from fsva.session.session import SessionSettings
from fsva.turn.endpoint import TurnSettings
from fsva.worker.control import ControlClient
from fsva.worker.factory import local_providers, scripted_providers
from fsva.worker.transports import Transport, default_public_url, select_transport
from fsva.worker.worker import Worker, WorkerConfig

MIN_KEY_CHARS = 32
KEY_CHARS = re.compile(
    r"[A-Za-z0-9._~-]+"
)  # the set .env.example allows: a key lands in XML, a command line and a header


def worker_key(env: Mapping[str, str]) -> str:
    """This worker's own key for the dispatcher. It never falls back to the FreeSWITCH key."""
    key = env.get("FSVA_WORKER_KEY", "")
    if len(key) < MIN_KEY_CHARS or not KEY_CHARS.fullmatch(key):
        raise SystemExit(
            f"FSVA_WORKER_KEY: need this worker's own key, at least {MIN_KEY_CHARS} characters of "
            "A-Z a-z 0-9 . _ ~ - (scripts/init_env.sh)"
        )
    return key


def _agents(env: dict[str, str]) -> tuple[str, ...]:
    return tuple(a.strip() for a in env.get("FSVA_AGENTS", "support").split(",") if a.strip()) or ("support",)


def _config(env: dict[str, str], static_token: str | None) -> WorkerConfig:
    agents = _agents(env)
    for name in agents:
        try:
            load_agent(name)
        except Exception as e:
            raise SystemExit(f"FSVA_AGENTS: cannot load agent {name!r}: {type(e).__name__}") from e
    return WorkerConfig(
        worker_id=env.get("FSVA_WORKER_ID") or socket.gethostname(),  # not "w1": replicas must differ
        public_url=env.get("FSVA_PUBLIC_URL") or default_public_url(env),
        capacity=int(env.get("FSVA_CAPACITY", "8")),
        agents=agents,
        static_token=static_token,
    )


def _turn(env: dict[str, str]) -> TurnSettings:
    """End-of-turn silence limit from FSVA_COMMIT_AFTER_MS; an out-of-range value stops the worker at start."""
    base = TurnSettings()
    raw = env.get("FSVA_COMMIT_AFTER_MS", str(base.commit_after_ms))
    try:
        ms = int(raw)
    except ValueError:
        ms = -1
    if not base.transcribe_after_ms < ms <= base.max_pause_ms:
        raise SystemExit(
            f"FSVA_COMMIT_AFTER_MS={raw!r}: need an integer above {base.transcribe_after_ms} "
            f"and at most {base.max_pause_ms}"
        )
    return replace(base, commit_after_ms=ms)


def _settings(transport: Transport, transcripts: bool) -> SessionSettings:
    """A session waits as long as its transport's audio link keeps retrying (fsva.hold)."""
    return SessionSettings(log_transcripts=transcripts, reconnect_hold_s=transport.hold_s)


async def _serve(env: dict[str, str]) -> None:
    load_plugins(env)  # before the agents, providers and transport are looked up by name
    log = logging.getLogger("fsva.worker")
    transcripts = env.get("FSVA_LOG_TRANSCRIPTS") == "1"
    if transcripts:
        log.warning("FSVA_LOG_TRANSCRIPTS=1: caller words will be written to the logs")
    dispatcher = env.get("FSVA_DISPATCHER_URL", "")
    token = env.get("FSVA_WORKER_TOKEN") or None
    if not dispatcher and not token:
        raise SystemExit("set FSVA_DISPATCHER_URL (+FSVA_WORKER_KEY) or FSVA_WORKER_TOKEN")
    config = _config(env, None if dispatcher else token)
    fake = env.get("FSVA_PROVIDERS") == "fake"
    if fake:
        log.warning("providers FAKE: scripted STT and LLM, tone TTS. No models are used.")
    providers = scripted_providers(RealClock()) if fake else local_providers(env)
    transport = select_transport(env)
    worker = Worker(
        config,
        providers,
        settings=_settings(transport, transcripts),
        turn=_turn(env),
        transport=transport,
    )
    runner = web.AppRunner(worker.app())
    await runner.setup()
    host, port = env.get("FSVA_WORKER_HOST", "127.0.0.1"), int(env.get("FSVA_WORKER_PORT", "8765"))
    await web.TCPSite(runner, host, port).start()
    log.warning(
        "worker %s listening on %s:%s (%s)",
        config.worker_id,
        host,
        port,
        "dispatcher" if dispatcher else "no-dispatcher mode",
    )
    control = None
    if dispatcher:
        control = asyncio.create_task(ControlClient(worker, dispatcher, worker_key(env)).run())
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, stop.set)
    await stop.wait()
    await worker.drain()
    if control is not None:
        control.cancel()
    await runner.cleanup()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fsva-worker")
    parser.add_argument("--providers", choices=["fake", "local"], help="default: FSVA_PROVIDERS, else local")
    args = parser.parse_args(argv)
    env = dict(os.environ)
    if args.providers:
        env["FSVA_PROVIDERS"] = args.providers
    setup_logging(env.get("FSVA_LOG_FILE"))
    asyncio.run(_serve(env))


if __name__ == "__main__":
    main()
