"""Dispatcher: HTTP /v1/calls for FreeSWITCH, control WebSocket /v1/workers for workers.

It never controls FreeSWITCH and never sees audio. It picks a worker, asks it to hold a
slot with a fresh 32-byte token, and answers with the worker URL and token, or 503.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from typing import Any, Literal

from aiohttp import WSCloseCode, WSMsgType, web

from fsva.clock import Clock, RealClock
from fsva.dispatcher.auth import KEY_HEADER as KEY_HEADER  # re-export: old import path
from fsva.dispatcher.auth import REPLACED_CLOSE_CODE as REPLACED_CLOSE_CODE
from fsva.dispatcher.auth import same_secret
from fsva.dispatcher.registry import MAX_WORKER_CAPACITY, Registry, Reservation, WorkerInfo
from fsva.dispatcher.roster import Roster, RosterEntry
from fsva.metrics.events import DispatcherMetrics
from fsva.metrics.log import LOGGER, log_event
from fsva.reasons import Reason, log_reason

PROM_HEADERS = {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"}
RESERVE_TIMEOUT_S = 0.3  # two tries must fit inside mod_curl's 1 s timeout
_UUID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_AGENT = re.compile(r"^[a-z0-9_]{1,32}$")


def valid_ids(call_uuid: str, agent: str) -> bool:
    return bool(_UUID.match(call_uuid) and _AGENT.match(agent))


LOG_EVERY_S = 10.0
MAX_ID_CHARS = 64
WS_HEARTBEAT_S = 5.0  # a worker sends every 2 s; the server pings too so a half-open socket is dropped


class Dispatcher:
    def __init__(  # noqa: PLR0913  timing and injection knobs with defaults
        self,
        key: str,
        roster: Roster,
        clock: Clock | None = None,
        reserve_timeout_s: float = RESERVE_TIMEOUT_S,
        reservation_ttl_s: float = 5.0,
        heartbeat_timeout_s: float = 6.0,
    ):
        if not key:
            raise ValueError("dispatcher key is required")
        if roster.match(key) is not None:
            raise ValueError("dispatcher key is also a worker key: one key must not open both doors")
        self._key = key  # the FreeSWITCH key: it opens /v1/calls and nothing else
        self._roster = roster  # worker keys: they open /v1/workers and nothing else
        self.registry = Registry(clock or RealClock(), heartbeat_timeout_s, reservation_ttl_s)
        self.metrics = DispatcherMetrics()
        self.registry.on_expired = lambda n: self.metrics.expired.inc(n)
        self._clock = clock or RealClock()
        self._logged_at: dict[
            str, float
        ] = {}  # event name -> last time logged (names are ours, never a client's)
        self._closing: set[asyncio.Task[None]] = set()
        self._reserve_timeout = reserve_timeout_s
        self._sockets: dict[str, web.WebSocketResponse] = {}
        self._pending: dict[
            tuple[int, str], asyncio.Future[bool]
        ] = {}  # (socket, req_id): only that socket answers
        self._log = logging.getLogger(LOGGER + ".dispatcher")

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/v1/calls", self._calls)
        app.router.add_get("/v1/workers", self._workers_ws)
        app.router.add_get("/healthz", self._health)
        app.router.add_get("/metrics", self._metrics)
        app.on_shutdown.append(self._close_sockets)
        return app

    async def _close_sockets(self, app: web.Application) -> None:
        for task in list(self._closing):
            task.cancel()
        for ws in list(self._sockets.values()):
            await ws.close(code=WSCloseCode.GOING_AWAY, message=b"dispatcher shutdown")

    def _authorized(self, request: web.Request) -> bool:
        return same_secret(request.headers.get(KEY_HEADER, ""), self._key)

    def _log_limited(self, event: str, **fields: Any) -> None:
        """One line per event name per 10 s: a flood of refusals or takeovers cannot fill the log."""
        now = self._clock.now()
        if now - self._logged_at.get(event, -1e9) >= LOG_EVERY_S:
            self._logged_at[event] = now
            log_event(self._log, event, **fields)

    @staticmethod
    def _id_list(value: object, limit: int) -> list[str] | None:
        """A list of ids, or None. Each is text of 1 to 64 characters and the list has at most limit items."""
        if not isinstance(value, list) or len(value) > limit:
            return None
        if not all(isinstance(v, str) and 1 <= len(v) <= MAX_ID_CHARS for v in value):
            return None
        return list(value)

    async def _lists_pass(
        self, ws: web.WebSocketResponse, entry: RosterEntry, kind: object, data: dict[str, Any]
    ) -> bool:
        """Register and heartbeat carry id lists. A bad one closes the socket with 1008. A heartbeat must carry
        calls: a missing list is not read as "no calls". The call lists may hold the worker's max capacity plus
        the reservations this dispatcher holds for it; the agents list at most the roster's agents."""
        if kind not in ("register", "heartbeat"):
            return True
        held = sum(1 for r in self.registry.reservations.values() if r.worker_id == entry.worker_id)
        limits = {"calls": entry.max_capacity + held, "reserved": entry.max_capacity + held}
        if kind == "register":
            limits["agents"] = len(entry.agents)
        required = ("calls",) if kind == "heartbeat" else ()
        for field in set(limits) | set(required):
            if field in data or field in required:
                ids = self._id_list(data.get(field), limits[field])
                if ids is None:
                    log_event(
                        self._log, "register_refused", worker_id=entry.worker_id, why="lists", kind=kind
                    )
                    await ws.close(code=WSCloseCode.POLICY_VIOLATION, message=b"bad call list")
                    return False
                data[field] = ids
        return True

    def _worker_entry(self, request: web.Request) -> RosterEntry | None:
        entry = self._roster.match(request.headers.get(KEY_HEADER, ""))
        if entry is None:
            self.metrics.worker_auth_refused.inc()  # no label: a client chooses nothing that is counted
            self._log_limited("worker_auth_refused", remote=request.remote)
        return entry

    async def _metrics(self, request: web.Request) -> web.Response:
        self.registry.expire()  # expiry is lazy; count it now
        n = dict.fromkeys(("healthy", "unhealthy", "draining"), 0)
        for w in self.registry.workers.values():
            n["draining" if w.draining else "healthy" if self.registry.healthy(w) else "unhealthy"] += 1
        for state, count in n.items():
            self.metrics.workers.set(count, state=state)
        return web.Response(body=self.metrics.registry.render().encode(), headers=PROM_HEADERS)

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
        if not valid_ids(call_uuid, agent):
            return web.Response(status=400, text="bad request")
        r = await self.place(call_uuid, agent, exclude)
        if r is None:
            log_event(self._log, "no_capacity", call_uuid=call_uuid, agent=agent)
            log_reason(self._log, Reason.NO_CAPACITY, call_uuid=call_uuid, agent=agent)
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
        outcome = "no_capacity"  # becomes the last failure if a worker was asked and said no
        for attempt in range(2):
            cands = self.registry.candidates(agent, tried)
            if not cands:
                break
            if attempt:
                self.metrics.retries.inc()
            w = cands[0]
            tried.add(w.worker_id)
            token = secrets.token_urlsafe(32)
            answer = await self._ask(w, call_uuid, agent, token)
            if answer == "reserved":
                self.metrics.placements.inc(outcome="ok")
                log_event(self._log, "placed", call_uuid=call_uuid, worker_id=w.worker_id)
                sock = self._sockets.get(w.worker_id)
                return self.registry.reserve(call_uuid, w.worker_id, agent, token, id(sock) if sock else 0)
            outcome = answer
        self.metrics.placements.inc(outcome=outcome)
        return None

    async def _ask(
        self, w: WorkerInfo, call_uuid: str, agent: str, token: str
    ) -> Literal["reserved", "refused", "error"]:
        ws = self._sockets.get(w.worker_id)
        if ws is None or ws.closed:
            return "error"
        req_id = secrets.token_urlsafe(16)
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[(id(ws), req_id)] = fut
        try:
            await ws.send_json(
                {"type": "reserve", "req_id": req_id, "call_uuid": call_uuid, "agent": agent, "token": token}
            )
            return "reserved" if await asyncio.wait_for(fut, self._reserve_timeout) else "refused"
        except (TimeoutError, ConnectionError, RuntimeError):
            log_event(self._log, "worker_silent", worker_id=w.worker_id, call_uuid=call_uuid)
            return "error"
        finally:
            self._pending.pop((id(ws), req_id), None)

    async def _workers_ws(self, request: web.Request) -> web.StreamResponse:
        entry = self._worker_entry(request)
        if entry is None:
            return web.Response(status=401, text="denied")
        ws = web.WebSocketResponse(heartbeat=WS_HEARTBEAT_S)
        await ws.prepare(request)
        worker_id: str | None = None
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                data: dict[str, Any] = json.loads(msg.data)
                kind = data.get("type")
                if not await self._lists_pass(ws, entry, kind, data):
                    break
                if kind == "register":
                    if not await self._register(ws, entry, data):
                        break
                    worker_id = entry.worker_id
                elif worker_id is None:
                    break  # register must come first
                else:
                    self._on_worker_msg(worker_id, ws, kind, data)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            log_event(self._log, "bad_control_message", worker_id=worker_id, error=type(e).__name__)
        finally:
            if worker_id is not None and self._sockets.get(worker_id) is ws:
                del self._sockets[worker_id]
                self.registry.disconnected(worker_id)
                log_event(self._log, "worker_gone", worker_id=worker_id)
        return ws

    async def _register(self, ws: web.WebSocketResponse, entry: RosterEntry, data: dict[str, Any]) -> bool:
        """False (and the socket closed) when the register is refused. Id, address, agents and capacity limits
        come from the roster; the message may only narrow them."""
        worker_id = entry.worker_id
        if data.get("worker_id", worker_id) != worker_id:  # the key says who this is
            log_event(self._log, "register_refused", worker_id=worker_id, why="identity")
            await ws.close(code=WSCloseCode.POLICY_VIOLATION, message=b"not this key's worker id")
            return False
        capacity = data.get("capacity", 1)
        if type(capacity) is not int or not 0 <= capacity <= MAX_WORKER_CAPACITY:
            log_event(self._log, "register_refused", worker_id=worker_id, why="capacity")
            await ws.close(code=WSCloseCode.POLICY_VIOLATION, message=b"bad capacity")
            return False
        said = data.get("agents")
        agents = set(entry.agents) if said is None else set(entry.agents) & {str(a) for a in said}
        old = self._sockets.get(worker_id)
        allowed = min(capacity, entry.max_capacity)
        if allowed < capacity:
            self._log_limited("register_clamped", worker_id=worker_id, asked=capacity, allowed=allowed)
        self.registry.register(
            worker_id,
            entry.address,
            agents,
            allowed,
            set(data.get("calls", [])),
            set(data.get("reserved", [])),
            id(ws),
        )
        self._sockets[worker_id] = ws  # the new socket owns the id before the old one is closed
        log_event(
            self._log,
            "worker_registered",
            worker_id=worker_id,
            calls=len(data.get("calls", [])),
            epoch=self.registry.workers[worker_id].epoch,
        )
        if old is not None and old is not ws and not old.closed:
            self.metrics.worker_replaced.inc()
            self._log_limited("worker_replaced", worker_id=worker_id)
            for (sock, _), fut in list(
                self._pending.items()
            ):  # a reserve on the old socket will never be answered
                if sock == id(old) and not fut.done():
                    fut.set_exception(ConnectionError("worker socket replaced"))
            # Not awaited: a mute old client would hold the close handshake open and stall this new socket.
            task = asyncio.create_task(self._close_replaced(old))
            self._closing.add(task)
            task.add_done_callback(self._close_done)
        return True

    def _close_done(self, task: asyncio.Task[None]) -> None:
        self._closing.discard(task)
        if (
            not task.cancelled() and task.exception() is not None
        ):  # read it, so asyncio does not log "never retrieved"
            log_event(self._log, "worker_close_failed", error=type(task.exception()).__name__)

    async def _close_replaced(self, old: web.WebSocketResponse) -> None:
        await old.close(code=REPLACED_CLOSE_CODE, message=b"replaced by a new register")

    def _on_worker_msg(
        self, worker_id: str, ws: web.WebSocketResponse, kind: object, data: dict[str, Any]
    ) -> None:
        if self._sockets.get(worker_id) is not ws:
            return  # checked when applied: a message read before a takeover must not act after it
        if kind == "heartbeat":
            self.registry.heartbeat(worker_id, set(data.get("calls", [])))
        elif kind in ("reserved", "refused"):
            fut = self._pending.get((id(ws), str(data.get("req_id"))))
            if fut is not None and not fut.done():
                fut.set_result(kind == "reserved")
        elif kind == "call_ended":
            self.registry.call_ended(worker_id, str(data.get("call_uuid")), id(ws))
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
