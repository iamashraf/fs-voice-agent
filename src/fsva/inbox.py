"""Event queue bounded for audio: when full, the oldest frame goes and is counted."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable

from fsva.transport.base import AudioIn


class Inbox:
    def __init__(self, max_audio: int):
        self._items: deque[object] = deque()
        self._audio = 0
        self._max = max_audio
        self._ready = asyncio.Event()
        self.dropped = 0

    def put(self, item: object) -> None:
        # Non-audio events come from a fixed set of tasks a few at a time, so only audio is capped.
        if isinstance(item, AudioIn):
            if self._audio >= self._max:
                for i, old in enumerate(self._items):
                    if isinstance(old, AudioIn):
                        del self._items[i]
                        self._audio -= 1
                        self.dropped += 1
                        break
            self._audio += 1
        self._items.append(item)
        self._ready.set()

    def discard(self, match: Callable[[object], bool]) -> None:
        """Drop queued items that match. Audio is never discarded, so the audio count stays right."""
        self._items = deque(i for i in self._items if isinstance(i, AudioIn) or not match(i))

    async def get(self) -> object:
        while not self._items:
            self._ready.clear()
            await self._ready.wait()
        item = self._items.popleft()
        if isinstance(item, AudioIn):
            self._audio -= 1
        return item
