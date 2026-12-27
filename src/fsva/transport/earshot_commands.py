"""Outbound commands (transfer, hangup) over the earshot socket, matched to command_result replies."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from fsva.clock import Clock, with_timeout

COMMAND_TIMEOUT_S = 2.0


class CommandChannel:
    def __init__(
        self,
        clock: Clock,
        socket: Callable[[], Any],
        ended: Callable[[], bool],
        log: Callable[..., None],
    ):
        self._clock = clock
        self._socket = socket
        self._ended = ended
        self._log = log
        self._cmds = 0
        self._waiters: dict[str, asyncio.Future[bool]] = {}

    def on_result(self, msg: dict[str, Any]) -> None:
        fut = self._waiters.pop(str(msg.get("id")), None)
        if fut is not None and not fut.done():
            fut.set_result(msg.get("ok") is not False)

    def resolve_all(self) -> None:
        for fut in self._waiters.values():
            if not fut.done():
                fut.set_result(True)  # stop counts as success for a pending command

    async def send(self, body: dict[str, Any]) -> bool:
        """True when the module answers ok:true or the call stops. False for ok:false, no socket, a send error or no answer in 2 s."""
        ws = self._socket()
        if self._ended() or ws is None:
            self._log("command_not_sent", action=body["action"])
            return False
        self._cmds += 1
        cid = f"c{self._cmds}"
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._waiters[cid] = fut
        try:
            await ws.send(json.dumps({**body, "id": cid}))
            return bool(await with_timeout(self._clock, fut, COMMAND_TIMEOUT_S))
        except TimeoutError:
            self._log("command_timeout", action=body["action"])
        except Exception as e:
            self._log("command_failed", error=type(e).__name__)
        finally:
            self._waiters.pop(cid, None)
        return False
