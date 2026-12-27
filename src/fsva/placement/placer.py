"""Place a call on a worker: the same steps as freeswitch/scripts/fsva_place.lua, over a small channel interface."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from fsva.metrics.log import LOGGER, log_event

# Equal to START_OPTS in fsva_place.lua; tests/unit/test_placer.py compares them.
START_OPTS = (
    "proto=twilio dtmf=on vad=on commands=transfer,hangup "
    "connect_timeout=2 liveness=5 ping=1 reconnect_deadline=3"
)
ATTEMPTS = 2
POLLS = 40  # x 50 ms: a worker has 2 s to connect
POLL_S = 0.05

_UUID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_AGENT = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")  # as in the Lua script
_ID = re.compile(r"^[\w.:-]{1,64}$")
_URL = re.compile(r"^wss?://[^\s\x00-\x1f\x7f]+$")
_TOKEN = re.compile(r"^[\w.~+/=-]{1,256}$")

Outcome = Literal["connected", "fallback", "hangup"]


@dataclass(frozen=True)
class Granted:
    id: str
    url: str
    token: str


# (call uuid, agent, worker ids to skip) -> a worker, or the dispatcher's busy reason
Reserver = Callable[[str, str, frozenset[str]], Awaitable[Granted | str]]


class FsChannel(Protocol):
    uuid: str
    agent: str

    async def api(self, cmd: str) -> str: ...
    async def getvar(self, name: str) -> str: ...
    async def setvar(self, name: str, value: str) -> None: ...
    async def park(self) -> None: ...
    async def fallback(self) -> None: ...  # send the call to fsva_to_fallback
    async def alive(self) -> bool: ...


class Placer:
    def __init__(
        self,
        chan: FsChannel,
        reserve: Reserver,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        before: Callable[[], Awaitable[bool]] | None = None,
    ):
        self._c = chan
        self._reserve = reserve
        self._sleep = sleep
        self._before = before  # runs once the ids are valid, before any worker command; False: fall back
        self._log = logging.getLogger(LOGGER + ".placer")

    async def run(self) -> Outcome:
        c = self._c
        if not _UUID.fullmatch(c.uuid):  # peer input: nothing is sent to FreeSWITCH before this
            return await self._fallback(1, "bad uuid")
        if not _AGENT.fullmatch(c.agent):
            return await self._fallback(1, "bad agent name")
        if self._before is not None and not await self._before():
            return await self._fallback(1, "before-hook failed")
        await c.setvar("fsva_state", "placing")
        exclude: list[str] = []
        for attempt in range(1, ATTEMPTS + 1):
            w = await self._ask(exclude)
            if isinstance(w, str):
                return await self._fallback(attempt, w)
            ok = await self._try(w)
            if ok is None:
                return "hangup"
            if ok:
                log_event(self._log, "esl_connected", call_uuid=c.uuid, worker_id=w.id)
                await c.park()
                return "connected"
            log_event(self._log, "esl_worker_not_connected", call_uuid=c.uuid, worker_id=w.id)
            exclude.append(w.id)
        return await self._fallback(ATTEMPTS, "second worker failed too")

    async def _fallback(self, attempt: int, why: str) -> Outcome:
        log_event(self._log, "esl_fallback", call_uuid=self._c.uuid, attempt=attempt, why=why)
        await self._c.fallback()
        return "fallback"

    async def _ask(self, exclude: list[str]) -> Granted | str:
        try:
            w = await self._reserve(self._c.uuid, self._c.agent, frozenset(exclude))
        except Exception as e:  # the dispatcher is in process; a bug there must still end in the fallback
            return f"no usable dispatcher answer ({type(e).__name__})"
        if isinstance(w, str):
            return "dispatcher busy: " + w[:60]
        if not (_ID.fullmatch(w.id) and _URL.fullmatch(w.url) and _TOKEN.fullmatch(w.token)):
            return "no usable dispatcher answer (bad characters)"
        return w

    async def _try(self, w: Granted) -> bool | None:
        """True: connected. False: not connected in 2 s, stream stopped. None: the caller hung up."""
        c = self._c
        await c.setvar("earshot_failed", "false")
        await c.setvar("EARSHOT_AUTH", "Bearer " + w.token)  # mod_earshot clears it after each start
        r = await c.api(f"earshot {c.uuid} start {w.url} {START_OPTS}")
        if r.startswith("+OK"):
            for _ in range(POLLS):
                if not await c.alive():
                    return None
                if await c.getvar("earshot_failed") == "true":
                    break
                if '"ws_connected":1' in await c.api(f"earshot {c.uuid} status"):
                    # State first, so a gave_up after this point reaches fsva_on_error.lua; then recheck.
                    await c.setvar("fsva_state", "connected")
                    if await c.getvar("earshot_failed") != "true":
                        return True
                    await c.setvar("fsva_state", "placing")
                    break
                await self._sleep(POLL_S)
        else:
            log_event(self._log, "esl_start_refused", call_uuid=c.uuid, reply=r.strip()[:80])
        await c.api(f"earshot {c.uuid} stop")
        return False
