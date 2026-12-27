"""The ESL server: FreeSWITCH (dialplan `socket`) connects here, once per call, on ext 5002.

Runs inside the dispatcher process and calls its Registry directly. Closing the socket, on any
error or when the call is done, lets the dialplan continue to the fallback transfer.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator

from aiohttp import web

from fsva.dispatcher.server import Dispatcher, valid_ids
from fsva.metrics.log import LOGGER, log_event
from fsva.placement.esl import MAX_LINE, EslChannel, EslConnection, EslError
from fsva.placement.placer import Granted, Placer, Reserver
from fsva.reasons import Reason, log_reason

PLACE_TIMEOUT_S = 20.0  # two attempts take about 6 s at most
HOLD_S = 1200.0  # the dialplan hangs the call up at 960 s
MAX_CONNECTIONS = 64
# Channel variables in the connect reply. The dialplan sets both: fsva_esl_key.lua sets the key, ext 5002 the agent.
AGENT_HEADER = "variable_fsva_agent"
KEY_HEADER = "variable_fsva_esl_key"


def dispatcher_reserver(d: Dispatcher) -> Reserver:
    log = logging.getLogger(LOGGER + ".esl")

    async def reserve(call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
        if not valid_ids(call_uuid, agent):
            return "bad request"
        r = await d.place(call_uuid, agent, set(exclude))
        if r is None:
            log_reason(log, Reason.NO_CAPACITY, call_uuid=call_uuid, agent=agent)
            return "no_worker"
        return Granted(r.worker_id, d.registry.workers[r.worker_id].address, r.token)

    return reserve


class EslServer:
    def __init__(  # noqa: PLR0913 -- one listener, five plain settings
        self,
        reserve: Reserver,
        host: str,
        port: int,
        key: str,
        hold_s: float = HOLD_S,
        limit: int = MAX_CONNECTIONS,
    ):
        if not key.strip():
            raise ValueError("FSVA_ESL_KEY is empty: the ESL listener will not start without a key")
        self._key = key.encode()
        self._reserve = reserve
        self._host, self._port = host, port
        self._hold_s = hold_s
        self._limit = limit
        self._tasks: set[asyncio.Task[None]] = set()
        self._server: asyncio.Server | None = None
        self._log = logging.getLogger(LOGGER + ".esl")

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._on_conn, self._host, self._port, limit=MAX_LINE * 2)
        return int(self._server.sockets[0].getsockname()[1])

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()

    async def _on_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        conn = EslConnection(reader, writer)
        if task is None or len(self._tasks) >= self._limit:
            conn.close()  # the dialplan falls back
            return
        self._tasks.add(task)
        try:
            await self._serve(conn)
        except (EslError, TimeoutError, OSError) as e:
            log_event(self._log, "esl_connection_failed", error=type(e).__name__)
        finally:
            self._tasks.discard(task)
            conn.close()

    async def _serve(self, conn: EslConnection) -> None:
        async with asyncio.timeout(PLACE_TIMEOUT_S):
            info = await conn.connect()
            # Outbound ESL has no login: this shared key is the only check, made before any reservation.
            if not hmac.compare_digest(info.get(KEY_HEADER, "").encode(), self._key):
                log_reason(self._log, Reason.ESL_KEY_REJECTED)  # no peer text: the call id is not trusted yet
                return
            agent = info.get(AGENT_HEADER) or "support"
            chan = EslChannel(conn, info.get("Unique-ID", ""), agent)
            outcome = await Placer(chan, self._reserve, before=chan.clear_esl_key).run()
        if outcome == "connected":
            await conn.myevents()
            await conn.linger()
            await conn.wait_hangup(self._hold_s)


def attach(app: web.Application, d: Dispatcher, host: str, port: int, key: str) -> None:
    """Start the ESL server with the dispatcher's web app and stop it with it."""
    server = EslServer(dispatcher_reserver(d), host, port, key)

    async def lifecycle(_: web.Application) -> AsyncIterator[None]:  # code before yield runs at start
        await server.start()
        yield
        await server.close()

    app.cleanup_ctx.append(lifecycle)
