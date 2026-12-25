"""Provider interfaces (spec section 9). Session code depends only on these."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


class SpeechToText(Protocol):
    async def push(self, pcm: bytes) -> None: ...

    async def transcribe(self) -> str:
        """Text for all audio pushed so far; keeps the audio."""
        ...

    async def reset(self) -> None: ...


@dataclass(frozen=True)
class TokenDelta:
    text: str


@dataclass(frozen=True)
class ToolCallRequest:
    call_id: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)


LlmEvent = TokenDelta | ToolCallRequest

ChatMessage = Mapping[str, Any]
ToolSchema = Mapping[str, Any]


class LanguageModel(Protocol):
    def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]: ...


class TextToSpeech(Protocol):
    @property
    def sample_rate(self) -> int: ...

    def speak(self, text: str) -> AsyncIterator[bytes]:
        """16-bit mono PCM at sample_rate."""
        ...
