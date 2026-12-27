"""Call transports the worker can run on: name -> factory. FSVA_TRANSPORT picks one (default earshot)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Protocol

from aiohttp import WSCloseCode, WSMsgType, web

from fsva.clock import Clock
from fsva.metrics.log import log_event
from fsva.registry import Registry, select
from fsva.transport.base import CallAudio, CallControl, CallInfo
from fsva.transport.earshot import EarshotCall

Admit = Callable[[str, str], "TransportCall | None"]  # (call uuid, token) -> the call, or None to refuse


class TransportCall(CallAudio, CallControl, Protocol):
    gap_frames: int

    @property
    def ended(self) -> bool: ...

    async def close(self) -> None: ...


class Transport(Protocol):
    def new_call(self, info: CallInfo, clock: Clock) -> TransportCall: ...

    def routes(self, app: web.Application, admit: Admit, log: logging.Logger) -> None:
        """Add the HTTP or WebSocket routes the call's media arrives on."""
        ...


class _AioSocket:
    def __init__(self, ws: web.WebSocketResponse):
        self._ws = ws

    async def send(self, text: str) -> None:
        await self._ws.send_str(text)

    async def close(self) -> None:
        await self._ws.close()


class EarshotTransport:
    """mod_earshot: FreeSWITCH connects a WebSocket to /earshot with the reservation token."""

    def __init__(self) -> None:
        self.sockets: set[web.WebSocketResponse] = set()

    def new_call(self, info: CallInfo, clock: Clock) -> TransportCall:
        return EarshotCall(info, clock)

    def routes(self, app: web.Application, admit: Admit, log: logging.Logger) -> None:
        async def earshot(request: web.Request) -> web.StreamResponse:
            token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            uuid = request.headers.get("X-Channel-UUID", "").strip()
            call = admit(uuid, token) if uuid and token else None
            if not isinstance(call, EarshotCall):
                log_event(log, "socket_refused", call_uuid=uuid or None)
                return web.Response(status=401, text="denied")
            ws = web.WebSocketResponse(max_msg_size=1 << 20)
            await ws.prepare(request)
            sock = _AioSocket(ws)
            self.sockets.add(ws)
            try:
                await call.attach(sock)
                async for msg in ws:
                    if msg.type == WSMsgType.TEXT:
                        call.on_text(msg.data)
                    elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                        break
            finally:
                self.sockets.discard(ws)
                call.on_socket_closed(sock)
            return ws

        async def close_sockets(app: web.Application) -> None:
            for ws in list(self.sockets):
                await ws.close(code=WSCloseCode.GOING_AWAY, message=b"worker shutdown")

        app.router.add_get("/earshot", earshot)
        app.on_shutdown.append(close_sockets)


TRANSPORTS: Registry[Callable[[], Transport]] = Registry("transport")
TRANSPORTS.register("earshot", EarshotTransport)


def select_transport(env: Mapping[str, str]) -> Transport:
    return select(TRANSPORTS, "FSVA_TRANSPORT", "earshot", env)()
