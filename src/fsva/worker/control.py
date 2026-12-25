"""Worker side of the control WebSocket: register, heartbeat every 2 s, answer reserve."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp

from fsva.dispatcher.server import KEY_HEADER
from fsva.metrics.log import LOGGER, log_event
from fsva.worker.worker import Worker


class ControlClient:
    def __init__(self, worker: Worker, url: str, key: str, heartbeat_s: float = 2.0, retry_s: float = 1.0):
        self._worker = worker
        self._url = url
        self._key = key
        self._hb = heartbeat_s
        self._retry = retry_s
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
                    http.ws_connect(self._url, headers={KEY_HEADER: self._key}) as ws,
                ):
                    self._ws = ws
                    await self._send(self._register_msg())
                    if self._worker.draining:
                        await self._send({"type": "draining"})
                    self.registered.set()
                    hb = asyncio.create_task(self._heartbeat())
                    try:
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                break
                            await self._on_message(json.loads(msg.data))
                    finally:
                        hb.cancel()
            except (aiohttp.ClientError, OSError, ValueError, KeyError, TypeError) as e:
                log_event(self._log, "control_down", error=repr(e))
            self._ws = None
            self.registered.clear()
            await asyncio.sleep(self._retry)

    def _register_msg(self) -> dict[str, Any]:
        c = self._worker.config
        return {
            "type": "register",
            "worker_id": c.worker_id,
            "address": c.public_url,
            "agents": list(c.agents),
            "capacity": c.capacity,
            "calls": list(self._worker.calls),
        }

    async def _heartbeat(self) -> None:
        while True:
            await self._send(
                {"type": "heartbeat", "free": self._worker.free, "calls": list(self._worker.calls)}
            )
            await asyncio.sleep(self._hb)

    async def _on_message(self, data: dict[str, Any]) -> None:
        if data.get("type") != "reserve":
            return
        reason = self._worker.reserve(str(data["call_uuid"]), str(data["agent"]), str(data["token"]))
        reply: dict[str, Any] = {"req_id": data.get("req_id"), "call_uuid": data["call_uuid"]}
        reply.update({"type": "reserved"} if reason is None else {"type": "refused", "reason": reason})
        await self._send(reply)

    async def _send(self, obj: dict[str, Any]) -> None:
        ws = self._ws
        if ws is not None and not ws.closed:
            try:
                await ws.send_str(json.dumps(obj))
            except (ConnectionError, RuntimeError) as e:
                log_event(self._log, "control_send_failed", error=repr(e))

    async def call_ended(self, uuid: str, reason: str, metrics: dict[str, Any]) -> None:
        await self._send({"type": "call_ended", "call_uuid": uuid, "reason": reason, "metrics": metrics})

    async def draining(self) -> None:
        await self._send({"type": "draining"})
