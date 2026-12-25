"""Dispatcher: HTTP /v1/calls for FreeSWITCH, control WebSocket /v1/workers for workers.

It never controls FreeSWITCH and never sees audio. It picks a worker, asks it to hold a
slot with a fresh 32-byte token, and answers with the worker URL and token, or 503.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import secrets
from typing import Any

from aiohttp import WSCloseCode, WSMsgType, web

from fsva.clock import Clock, RealClock
from fsva.dispatcher.registry import Registry, Reservation, WorkerInfo
from fsva.metrics.log import LOGGER, log_event

KEY_HEADER = "X-Fsva-Key"
RESERVE_TIMEOUT_S = 0.3  # two tries must fit inside mod_curl's 1 s timeout
_UUID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_AGENT = re.compile(r"^[a-z0-9_]{1,32}$")


class Dispatcher:
    def __init__(
        self,
        key: str,
        clock: Clock | None = None,
        reserve_timeout_s: float = RESERVE_TIMEOUT_S,
        reservation_ttl_s: float = 5.0,
        heartbeat_timeout_s: float = 6.0,
    ):
        if not key:
            raise ValueError("dispatcher key is required")
        self._key = key
        self.registry = Registry(clock or RealClock(), heartbeat_timeout_s, reservation_ttl_s)
        self._reserve_timeout = reserve_timeout_s
        self._sockets: dict[str, web.WebSocketResponse] = {}
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._seq = 0
        self._log = logging.getLogger(LOGGER + ".dispatcher")

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/v1/calls", self._calls)
        app.router.add_get("/v1/workers", self._workers_ws)
        app.router.add_get("/healthz", self._health)
        app.on_shutdown.append(self._close_sockets)
        return app

    async def _close_sockets(self, app: web.Application) -> None:
        for ws in list(self._sockets.values()):
            await ws.close(code=WSCloseCode.GOING_AWAY, message=b"dispatcher shutdown")

    def _authorized(self, request: web.Request) -> bool:
        return hmac.compare_digest(request.headers.get(KEY_HEADER, ""), self._key)

    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "workers": len(self.registry.workers)})

    async def _calls(self, request: web.Request) -> web.Response:
        text = request.query.get("format") == "text"
        if not self._authorized(request):
            return web.Response(status=401, text="denied")
        try:
            body = json.loads(await request.text())
            call_uuid, agent = str(body["call_uuid"]), str(body.get("agent", "support"))
            exclude = {str(x) for x in body.get("exclude", [])}
        except (ValueError, KeyError, TypeError):
            return web.Response(status=400, text="bad request")
        if not _UUID.match(call_uuid) or not _AGENT.match(agent):
            return web.Response(status=400, text="bad request")
        r = await self.place(call_uuid, agent, exclude)
        if r is None:
            log_event(self._log, "no_capacity", call_uuid=call_uuid, agent=agent)
            return web.Response(
                status=503,
                text="busy no_worker\n" if text else '{"error":"no_worker"}',
                content_type="text/plain" if text else "application/json",
            )
        w = self.registry.workers[r.worker_id]
        if text:
            return web.Response(text=f"ok {w.worker_id} {w.address} {r.token}\n")
        return web.json_response({"worker_id": w.worker_id, "url": w.address, "token": r.token})

    async def place(self, call_uuid: str, agent: str, exclude: set[str]) -> Reservation | None:
        tried = set(exclude)
        for _ in range(2):
            cands = self.registry.candidates(agent, tried)
            if not cands:
                return None
            w = cands[0]
            tried.add(w.worker_id)
            token = secrets.token_urlsafe(32)
            if await self._ask(w, call_uuid, agent, token):
                log_event(self._log, "placed", call_uuid=call_uuid, worker_id=w.worker_id)
                return self.registry.reserve(call_uuid, w.worker_id, agent, token)
        return None

    async def _ask(self, w: WorkerInfo, call_uuid: str, agent: str, token: str) -> bool:
        ws = self._sockets.get(w.worker_id)
        if ws is None or ws.closed:
            return False
        self._seq += 1
        req_id = f"r{self._seq}"
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await ws.send_json(
                {"type": "reserve", "req_id": req_id, "call_uuid": call_uuid, "agent": agent, "token": token}
            )
            return await asyncio.wait_for(fut, self._reserve_timeout)
        except (TimeoutError, ConnectionError, RuntimeError):
            log_event(self._log, "worker_silent", worker_id=w.worker_id, call_uuid=call_uuid)
            return False
        finally:
            self._pending.pop(req_id, None)

    async def _workers_ws(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.Response(status=401, text="denied")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        worker_id: str | None = None
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                data: dict[str, Any] = json.loads(msg.data)
                kind = data.get("type")
                if kind == "register":
                    worker_id = str(data["worker_id"])
                    self.registry.register(
                        worker_id,
                        str(data["address"]),
                        data.get("agents", []),
                        int(data.get("capacity", 1)),
                        set(data.get("calls", [])),
                    )
                    self._sockets[worker_id] = ws
                    log_event(
                        self._log, "worker_registered", worker_id=worker_id, calls=len(data.get("calls", []))
                    )
                elif worker_id is None:
                    break  # register must come first
                elif kind == "heartbeat":
                    self.registry.heartbeat(worker_id, set(data.get("calls", [])))
                elif kind in ("reserved", "refused"):
                    fut = self._pending.get(str(data.get("req_id")))
                    if fut is not None and not fut.done():
                        fut.set_result(kind == "reserved")
                elif kind == "call_ended":
                    self.registry.call_ended(worker_id, str(data.get("call_uuid")))
                    log_event(
                        self._log,
                        "call_ended",
                        worker_id=worker_id,
                        call_uuid=data.get("call_uuid"),
                        reason=data.get("reason"),
                        metrics=data.get("metrics", {}),
                    )
                elif kind == "draining":
                    self.registry.set_draining(worker_id)
                    log_event(self._log, "worker_draining", worker_id=worker_id)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            log_event(self._log, "bad_control_message", worker_id=worker_id, error=repr(e))
        finally:
            if worker_id is not None and self._sockets.get(worker_id) is ws:
                del self._sockets[worker_id]
                self.registry.disconnected(worker_id)
                log_event(self._log, "worker_gone", worker_id=worker_id)
        return ws
