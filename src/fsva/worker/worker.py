"""Agent worker: accepts mod_earshot WebSockets, one Session per call (spec section 8).

A socket is accepted only if its token and X-Channel-UUID match a reservation (or, in
no-dispatcher mode, the static token). If the socket closes without stop the session is
kept 9 s and the same token is accepted again while the session is alive.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSCloseCode, WSMsgType, web

from fsva.agents import load_agent
from fsva.agents.definition import Agent
from fsva.clock import Clock, RealClock
from fsva.dispatcher.auth import same_secret as _same
from fsva.metrics.events import WorkerMetrics
from fsva.metrics.log import LOGGER, log_event
from fsva.reasons import Reason, log_reason
from fsva.session.session import Session, SessionSettings
from fsva.transport.base import CallInfo
from fsva.transport.earshot import EarshotCall
from fsva.turn.endpoint import TurnSettings
from fsva.worker.factory import Providers, build_session

PROM_HEADERS = {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"}
CallEndedHook = Callable[[str, str, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class WorkerConfig:
    worker_id: str = "w1"
    public_url: str = "ws://host.containers.internal:8765/earshot"
    capacity: int = 20
    agents: tuple[str, ...] = ("support",)
    static_token: str | None = None  # no-dispatcher mode
    reservation_ttl_s: float = 5.0
    drain_s: float = 60.0
    fallback: str = "fsva_to_fallback"


@dataclass
class _Reservation:
    token: str
    agent: str
    expires_at: float


@dataclass
class LiveCall:
    uuid: str
    token: str
    call: EarshotCall
    session: Session
    task: asyncio.Task[None] | None = field(default=None, repr=False)


class _AioSocket:
    def __init__(self, ws: web.WebSocketResponse):
        self._ws = ws

    async def send(self, text: str) -> None:
        await self._ws.send_str(text)

    async def close(self) -> None:
        await self._ws.close()


class Worker:
    def __init__(
        self,
        config: WorkerConfig,
        providers: Providers,
        clock: Clock | None = None,
        settings: SessionSettings | None = None,
        turn: TurnSettings | None = None,
    ):
        self.config = config
        self._providers = providers
        self._clock = clock or RealClock()
        self._settings = settings
        self._turn = turn
        self.metrics = WorkerMetrics()
        self._log = logging.getLogger(f"{LOGGER}.worker.{id(self):x}")  # sessions log here too
        self._log.setLevel(logging.INFO)  # so metrics see events even when the root level is higher
        self._log.addHandler(self.metrics)
        self.calls: dict[str, LiveCall] = {}
        self.reservations: dict[str, _Reservation] = {}
        self.draining = False
        self._sockets: set[web.WebSocketResponse] = set()
        self.on_call_ended: CallEndedHook | None = None
        self.on_draining: Callable[[], Awaitable[None]] | None = None

    # --- capacity and reservations -------------------------------------------------
    def _expire(self) -> None:
        now = self._clock.now()
        for uuid in [u for u, r in self.reservations.items() if r.expires_at <= now]:
            del self.reservations[uuid]
            log_event(self._log, "reservation_expired", call_uuid=uuid)

    @property
    def free(self) -> int:
        self._expire()
        return self.config.capacity - len(self.calls) - len(self.reservations)

    def reserve(self, call_uuid: str, agent: str, token: str) -> str | None:
        """None when reserved, else the reason for refusing."""
        if self.draining:
            return "draining"
        if agent not in self.config.agents:
            return "unknown_agent"
        if call_uuid in self.calls or call_uuid in self.reservations:
            return "duplicate"
        if self.free <= 0:
            return "full"
        self.reservations[call_uuid] = _Reservation(
            token, agent, self._clock.now() + self.config.reservation_ttl_s
        )
        return None

    def admit(self, uuid: str, token: str) -> LiveCall | None:
        live = self.calls.get(uuid)
        if live is not None:  # reconnect: same token, only while the session is alive
            return live if _same(live.token, token) and not live.call.ended else None
        self._expire()
        r = self.reservations.get(uuid)
        if r is not None and _same(r.token, token):
            agent = load_agent(r.agent)  # a bad agent leaves the reservation for the dispatcher's expiry
            del self.reservations[uuid]
            return self._start(uuid, token, agent)
        st = self.config.static_token
        if st and _same(st, token) and not self.draining and self.free > 0:
            return self._start(uuid, token, load_agent(self.config.agents[0]))
        return None

    def _start(self, uuid: str, token: str, agent: Agent) -> LiveCall:
        call = EarshotCall(CallInfo(uuid, 8000, {"agent": agent.name}), self._clock)
        session = build_session(
            agent, call, call, self._providers, self._clock, self._settings, self._log, self._turn
        )
        live = LiveCall(uuid, token, call, session)
        self.calls[uuid] = live
        live.task = asyncio.create_task(self._run(live))
        live.task.add_done_callback(self._task_done)
        log_event(
            self._log, "call_started", call_uuid=uuid, agent=agent.name, prompt_version=agent.prompt_version
        )
        return live

    async def _run(self, live: LiveCall) -> None:
        reason = "error"
        try:
            reason = (await live.session.run()).value
        finally:
            self.calls.pop(live.uuid, None)
            await live.call.close()
            s = live.session
            summary = {
                "turns": len([m for m in s.history if m.role == "user"]),
                "interruptions": s.interruptions,
                "dropped_frames": s.dropped_frames,
                "gap_frames": live.call.gap_frames,
            }
            log_event(self._log, "call_finished", call_uuid=live.uuid, reason=reason, **summary)
            if self.on_call_ended is not None:
                await self.on_call_ended(live.uuid, reason, summary)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            self._log.error("call task failed", exc_info=exc)

    async def drain(self) -> None:
        """SIGTERM: take no new calls, wait up to drain_s, then hand the rest to the fallback."""
        self.draining = True
        if self.on_draining is not None:
            await self.on_draining()
        waited = 0.0
        while self.calls and waited < self.config.drain_s:
            await self._clock.sleep(0.2)
            waited += 0.2
        for live in list(self.calls.values()):
            log_event(self._log, "drain_transfer", call_uuid=live.uuid)
            log_reason(self._log, Reason.DRAIN_TRANSFER, call_uuid=live.uuid)
            try:
                await live.call.transfer(self.config.fallback)
            except Exception as e:
                log_event(self._log, "drain_transfer_failed", call_uuid=live.uuid, error=repr(e))

    # --- HTTP -----------------------------------------------------------------------------
    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/earshot", self._earshot)
        app.router.add_get("/healthz", self._health)
        app.router.add_get("/metrics", self._metrics)
        app.on_shutdown.append(self._close_sockets)
        return app

    async def _metrics(self, request: web.Request) -> web.Response:
        self.metrics.active.set(len(self.calls))
        self.metrics.capacity.set(self.config.capacity)
        return web.Response(body=self.metrics.registry.render().encode(), headers=PROM_HEADERS)

    async def _close_sockets(self, app: web.Application) -> None:
        for ws in list(self._sockets):
            await ws.close(code=WSCloseCode.GOING_AWAY, message=b"worker shutdown")

    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {"ok": True, "calls": len(self.calls), "free": self.free, "draining": self.draining}
        )

    async def _earshot(self, request: web.Request) -> web.StreamResponse:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        uuid = request.headers.get("X-Channel-UUID", "").strip()
        live = self.admit(uuid, token) if uuid and token else None
        if live is None:
            log_event(self._log, "socket_refused", call_uuid=uuid or None)
            return web.Response(status=401, text="denied")
        ws = web.WebSocketResponse(max_msg_size=1 << 20)
        await ws.prepare(request)
        sock = _AioSocket(ws)
        self._sockets.add(ws)
        try:
            await live.call.attach(sock)
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    live.call.on_text(msg.data)
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            self._sockets.discard(ws)
            live.call.on_socket_closed(sock)
        return ws
