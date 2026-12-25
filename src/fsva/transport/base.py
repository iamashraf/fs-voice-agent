"""Audio boundary (spec section 4). Everything above it works with 16-bit mono PCM."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


@dataclass(frozen=True)
class CallInfo:
    call_id: str
    sample_rate: int = 8000
    metadata: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AudioIn:
    pcm: bytes
    received_at: float


@dataclass(frozen=True)
class Dtmf:
    digit: str


@dataclass(frozen=True)
class Played:
    utterance_id: str
    position_ms: int


@dataclass(frozen=True)
class ConnectionLost:
    pass


@dataclass(frozen=True)
class ConnectionRestored:
    pass


class EndReason(Enum):
    HANGUP = "hangup"
    TRANSFERRED = "transferred"
    LOST = "lost"
    ERROR = "error"


@dataclass(frozen=True)
class CallEnded:
    reason: EndReason


CallEvent = AudioIn | Dtmf | Played | ConnectionLost | ConnectionRestored | CallEnded


class CallAudio(Protocol):
    @property
    def info(self) -> CallInfo: ...

    def events(self) -> AsyncIterator[CallEvent]: ...

    async def play(self, utterance_id: str, pcm: bytes) -> None: ...

    async def finish(self, utterance_id: str) -> None: ...

    async def clear(self) -> Sequence[Played]: ...


class CallControl(Protocol):
    async def transfer(self, destination: str) -> None: ...

    async def hangup(self) -> None: ...


class CallSource(Protocol):
    def calls(self) -> AsyncIterator[tuple[CallAudio, CallControl]]: ...
