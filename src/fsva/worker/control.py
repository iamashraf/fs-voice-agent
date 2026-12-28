"""Worker side of the control WebSocket: register, heartbeat every 2 s, answer reserve."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from fsva.dispatcher.auth import KEY_HEADER as KEY_HEADER
from fsva.dispatcher.auth import REPLACED_CLOSE_CODE
from fsva.metrics.log import LOGGER, log_event
from fsva.worker.worker import Worker

MAX_BACKOFF_S = 15.0
REPLACED_MIN_BACKOFF_S = (
    5.0  # another process took this id: do not fight it in a tight loop (jitter makes it 2.5 s)
)
REPLACED_MAX_BACKOFF_S = 30.0


class ControlClient:
    def __init__(  # noqa: PLR0913  timing and injection knobs with defaults
        self,
        worker: Worker,
        url: str,
        key: str,
        heartbeat_s: float = 2.0,
        retry_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ):
        self._worker = worker
        self._url = url
        self._key = key
        self._hb = heartbeat_s
        self._retry = retry_s
        self._sleep = sleep
        self._jitter = jitter
        self._fails = 0
        self._replaced = 0  # closes with 4001 in a row
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._log = logging.getLogger(LOGGER + ".control")
        worker.on_call_ended = self.call_ended
        worker.on_draining = self.draining
        self.registered = asyncio.Event()

    async def run(self) -> None:
        """Keep a control connection up; after a dispatcher restart, re-register with running calls."""
        while True:
            try:
                async with (
                    aiohttp.ClientSession() as http,
                    http.ws_connect(self._url, headers={KEY_HEADER: self._key}, heartbeat=self._hb) as ws,
                ):
                    self._ws = ws
                    await self._send(self._register_msg())
                    if self._worker.draining:
                        await self._send({"type": "draining"})
                    self.registered.set()
                    self._fails = 0
                    hb = asyncio.create_task(self._heartbeat())
                    try:
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                break
                            try:
                                data = json.loads(msg.data)
                            except ValueError:
                                continue
                            await self._on_message(data)
                    finally:
                        hb.cancel()
                    if ws.close_code == REPLACED_CLOSE_CODE:
                        self._replaced += 1
                        log_event(self._log, "worker_replaced", closes=self._replaced)
                    else:
                        self._replaced = 0
            except (aiohttp.ClientError, OSError, ValueError, KeyError, TypeError) as e:
                log_event(self._log, "control_down", error=type(e).__name__)
            self._ws = None
            self.registered.clear()
            delay = min(MAX_BACKOFF_S, self._retry * 2 ** min(self._fails, 10))
            if self._replaced:
                delay = min(
                    REPLACED_MAX_BACKOFF_S,
                    max(REPLACED_MIN_BACKOFF_S, self._retry * 2 ** min(self._fails + self._replaced, 10)),
                )
            self._fails += 1
            await self._sleep(delay * (0.5 + self._jitter() / 2))

    def _register_msg(self) -> dict[str, Any]:
        c = self._worker.config
        return {
            "type": "register",
            "worker_id": c.worker_id,
            "address": c.public_url,
            "agents": list(c.agents),
            "capacity": c.capacity,
            "calls": list(self._worker.calls),
            # the dispatcher frees any reservation it holds for this worker that is not listed here
            "reserved": list(self._worker.reservations),
        }

    async def _heartbeat(self) -> None:
        while True:
            await self._send(
                {"type": "heartbeat", "free": self._worker.free, "calls": list(self._worker.calls)}
            )
            await asyncio.sleep(self._hb)

    async def _on_message(self, data: Any) -> None:
        if not isinstance(data, dict) or data.get("type") != "reserve":
            return
        want = [data.get(k) for k in ("call_uuid", "agent", "token")]
        reason = "malformed" if None in want else self._worker.reserve(*map(str, want))
        reply: dict[str, Any] = {"req_id": data.get("req_id"), "call_uuid": data.get("call_uuid")}
        reply.update({"type": "reserved"} if reason is None else {"type": "refused", "reason": reason})
        await self._send(reply)

    async def _send(self, obj: dict[str, Any]) -> None:
        ws = self._ws
        if ws is not None and not ws.closed:
            try:
                await ws.send_str(json.dumps(obj))
            except (ConnectionError, RuntimeError) as e:
                log_event(self._log, "control_send_failed", error=type(e).__name__)

    async def call_ended(self, uuid: str, reason: str, metrics: dict[str, Any]) -> None:
        await self._send({"type": "call_ended", "call_uuid": uuid, "reason": reason, "metrics": metrics})

    async def draining(self) -> None:
        await self._send({"type": "draining"})
