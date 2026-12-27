"""ReplyEngine contract (spec section 9). Engines describe call actions; the session does them."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class ReplyRequest:
    turn_id: int
    history: Sequence[Message]  # only what was said AND heard
    state: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolStarted:
    name: str
    call_id: str


@dataclass(frozen=True)
class ToolFinished:
    name: str
    call_id: str
    ok: bool
    result: str


@dataclass(frozen=True)
class CallAction:
    kind: str  # a name in fsva.replies.actions.ACTIONS
    destination: str | None = None


@dataclass(frozen=True)
class StateUpdate:
    state: Mapping[str, Any]
    durable: bool = False  # a tool already changed something: keep it even if the turn is cancelled


ReplyEvent = TextDelta | ToolStarted | ToolFinished | CallAction | StateUpdate


class ReplyEngine(Protocol):
    def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]: ...
