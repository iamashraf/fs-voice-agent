"""Events and per-reply state the session's own tasks post to its inbox."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import Any

from fsva.replies.base import CallAction, ReplyEvent

Spawn = Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]]


@dataclass(frozen=True)
class _Stt:
    epoch: int
    text: str


@dataclass(frozen=True)
class _Audio:
    turn_id: int
    index: int
    text: str
    pcm: bytes


@dataclass(frozen=True)
class _SentenceDone:
    turn_id: int
    index: int
    text: str


@dataclass(frozen=True)
class _Note:
    turn_id: int
    event: ReplyEvent


@dataclass(frozen=True)
class _FirstToken:
    turn_id: int


@dataclass(frozen=True)
class _Finished:
    turn_id: int


@dataclass(frozen=True)
class _Failed:
    turn_id: int
    stage: str
    error: str


@dataclass(frozen=True)
class _Timer:
    name: str
    gen: int


_ReplyMsg = _Audio | _SentenceDone | _Note | _FirstToken | _Finished | _Failed


class _TtsFailed(Exception):
    pass


@dataclass
class _Sentence:
    index: int
    text: str
    pcm: bytearray = field(default_factory=bytearray)  # kept until fully played
    tts_done: bool = False
    uid: str | None = None
    start: int = 0  # byte offset where the current utterance starts
    sent: int = 0  # bytes handed to the transport so far (absolute offset)
    finish_sent: bool = False
    heard_ms: int = 0
    resume_ms: int = 0


@dataclass
class _Reply:
    turn_id: int
    fixed: bool = False
    forced: bool = False  # final goodbye: not interruptible
    task: asyncio.Task[None] | None = None
    sentences: list[_Sentence] = field(default_factory=list)
    done: bool = False
    action: CallAction | None = None
    state: Mapping[str, Any] | None = None
    gen: int = 0
    marks: dict[str, float] = field(default_factory=dict)

    def sentence(self, index: int, text: str) -> _Sentence:
        while len(self.sentences) <= index:
            self.sentences.append(_Sentence(len(self.sentences), ""))
        s = self.sentences[index]
        s.text = s.text or text
        return s
