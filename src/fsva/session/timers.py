"""Named one-shot timers. A stale timer event is dropped by its generation number."""

from __future__ import annotations

import asyncio

from fsva.clock import Clock
from fsva.inbox import Inbox
from fsva.session.events import Spawn, _Timer


class Timers:
    def __init__(self, clock: Clock, inbox: Inbox, spawn: Spawn):
        self._clock, self._inbox, self._spawn = clock, inbox, spawn
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._gens: dict[str, int] = {}

    def set(self, name: str, seconds: float) -> None:
        self.cancel(name)
        self._tasks[name] = self._spawn(self._fire(name, self._gens[name], seconds))

    def cancel(self, *names: str) -> None:
        for name in names:
            self._gens[name] = self._gens.get(name, 0) + 1
            t = self._tasks.pop(name, None)
            if t is not None:
                t.cancel()

    def cancel_all(self) -> None:
        self.cancel(*self._tasks)

    def due(self, ev: _Timer) -> bool:
        """True if ev is the live timer of its name (and mark it spent)."""
        if self._gens.get(ev.name) != ev.gen:
            return False
        self._tasks.pop(ev.name, None)
        return True

    async def _fire(self, name: str, gen: int, seconds: float) -> None:
        await self._clock.sleep(seconds)
        self._inbox.put(_Timer(name, gen))
