"""Local providers: faster-whisper, Ollama, kokoro-onnx, plus a labelled macOS 'say' TTS fallback.

Model work runs in a thread executor, off the event loop. A thread cannot be cancelled:
the session ignores late results by turn_id.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import tempfile
import wave
from collections.abc import AsyncIterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import aiohttp
import numpy as np

from fsva.audio import resample
from fsva.metrics.log import log_event
from fsva.providers.base import ChatMessage, LlmEvent, TokenDelta, ToolCallRequest, ToolSchema


def _pool_size(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n < 1:
        raise ValueError(f"{name} must be an integer of 1 or more, got {raw!r}")
    return n


# Separate pools: a queued Whisper job must not delay another call's first audio. The defaults keep
# the old total of 4 and are not load tested. Each Whisper job also uses FSVA_WHISPER_THREADS cores.
_STT_POOL = ThreadPoolExecutor(max_workers=_pool_size("FSVA_STT_THREADS", 2), thread_name_prefix="fsva-stt")
_TTS_POOL = ThreadPoolExecutor(max_workers=_pool_size("FSVA_TTS_THREADS", 2), thread_name_prefix="fsva-tts")


async def _in_pool(pool: ThreadPoolExecutor, fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(pool, functools.partial(fn, *args, **kwargs))


async def _in_stt(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await _in_pool(_STT_POOL, fn, *args, **kwargs)


async def _in_tts(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await _in_pool(_TTS_POOL, fn, *args, **kwargs)


@functools.cache
def _whisper(model: str, device: str, compute_type: str, cpu_threads: int) -> Any:
    from faster_whisper import WhisperModel

    from fsva.providers.pinned import whisper_dir

    return WhisperModel(whisper_dir(model), device=device, compute_type=compute_type, cpu_threads=cpu_threads)


class WhisperStt:
    """Whisper invents words from noise: we only push audio the VAD marked as speech (plus pre-roll),
    turn off conditioning on earlier text, and drop segments that look like silence or guesses."""

    def __init__(  # noqa: PLR0913  model settings with defaults
        self,
        model: str = "base.en",
        device: str = "cpu",
        compute_type: str = "int8",
        rate: int = 8000,
        max_no_speech: float = 0.6,
        min_logprob: float = -1.0,
        cpu_threads: int = 4,  # 8 is faster alone (146 vs 214 ms) but stalls under CPU contention: 4 stayed at about 700 ms STT in A/B runs on a loaded host
    ):
        self._model = _whisper(model, device, compute_type, cpu_threads)
        self._rate = rate
        self._buf = bytearray()
        self._max_no_speech = max_no_speech
        self._min_logprob = min_logprob

    def warm(self) -> None:
        """One dummy transcription so the first caller does not pay for first-use setup."""
        self._run(np.zeros(16000, dtype=np.float32))

    async def push(self, pcm: bytes) -> None:
        self._buf += pcm

    async def reset(self) -> None:
        self._buf.clear()

    async def transcribe(self) -> str:
        pcm16k = resample(bytes(self._buf), self._rate, 16000)
        audio = np.frombuffer(pcm16k, dtype="<i2").astype(np.float32) / 32768.0
        if audio.size < 1600:
            return ""
        text: str = await _in_stt(self._run, audio)
        return text

    def _run(self, audio: np.ndarray) -> str:
        segments, _ = self._model.transcribe(
            audio, language="en", beam_size=1, condition_on_previous_text=False, without_timestamps=True
        )
        keep = [
            s.text.strip()
            for s in segments
            if s.no_speech_prob <= self._max_no_speech and s.avg_logprob >= self._min_logprob
        ]
        return " ".join(t for t in keep if t)


_log = logging.getLogger("fsva.llm")


def _ms(ns: object) -> int:
    return round(int(ns) / 1e6) if isinstance(ns, int) else 0  # Ollama reports nanoseconds


class OllamaLlm:
    """Streams /api/chat from an Ollama server (default localhost:11434) with tool calls."""

    def __init__(
        self,
        model: str = "llama3.2",
        base_url: str = "http://localhost:11434",
        timeout_s: float = 30.0,
    ):
        self._model = model
        self._url = base_url.rstrip("/") + "/api/chat"
        self._timeout = aiohttp.ClientTimeout(total=timeout_s, sock_connect=2.0)

    async def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [dict(m) for m in history],
            "stream": True,
            "options": {"temperature": 0.3},
        }
        if tools:
            body["tools"] = [dict(t) for t in tools]
        async with aiohttp.ClientSession(timeout=self._timeout) as http, http.post(self._url, json=body) as r:
            r.raise_for_status()
            n = 0
            async for raw in r.content:
                line = raw.strip()
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("done") and "prompt_eval_count" in chunk:
                    # prompt_eval_count is the whole prompt size; prompt_eval_ms shows what the cache saved (about 100 ms vs 300 when it misses)
                    log_event(
                        _log,
                        "llm_stats",
                        model=self._model,
                        prompt_eval_count=chunk["prompt_eval_count"],
                        prompt_eval_ms=_ms(chunk.get("prompt_eval_duration")),
                        eval_count=chunk.get("eval_count", 0),
                        eval_ms=_ms(chunk.get("eval_duration")),
                        load_ms=_ms(chunk.get("load_duration")),
                    )
                msg = chunk.get("message", {})
                if msg.get("content"):
                    yield TokenDelta(msg["content"])
                for call in msg.get("tool_calls") or []:
                    n += 1
                    fn = call.get("function", {})
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        args = json.loads(args or "{}")
                    yield ToolCallRequest(str(call.get("id") or f"t{n}"), str(fn.get("name", "")), args)


@functools.cache
def _kokoro(model_path: str, voices_path: str) -> Any:
    from kokoro_onnx import Kokoro

    return Kokoro(model_path, voices_path)


class KokoroTts:
    def __init__(self, model_path: str, voices_path: str, voice: str = "af_heart", speed: float = 1.0):
        self._tts = _kokoro(model_path, voices_path)
        self._voice = voice
        self._speed = speed

    @property
    def sample_rate(self) -> int:
        return 24000

    def warm(self) -> None:
        """First synthesis is about 3x slower than later ones (990 vs 333 ms): pay it at startup."""
        self._tts.create("Warm up.", voice=self._voice, speed=self._speed, lang="en-us")

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        samples, rate = await _in_tts(
            self._tts.create, text, voice=self._voice, speed=self._speed, lang="en-us"
        )
        pcm = (np.clip(np.asarray(samples), -1.0, 1.0) * 32767).astype("<i2").tobytes()
        yield pcm if rate == 24000 else resample(pcm, int(rate), 24000)


def warm_up(*models: Any) -> None:
    """Blocking, for startup before the worker serves calls. A failed warm-up only costs the first caller."""
    for m in models:
        try:
            m.warm()
            _log.info("warm-up done for %s", type(m).__name__)
        except Exception as e:
            _log.warning("warm-up failed for %s: %r", type(m).__name__, e)


class SayTts:
    """FALLBACK, not Kokoro: macOS 'say' straight to 8 kHz 16-bit PCM. Robotic, but needs no model."""

    @property
    def sample_rate(self) -> int:
        return 8000

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "say.wav")
            proc = await asyncio.create_subprocess_exec(
                "say",
                "-o",
                path,
                "--data-format=LEI16@8000",
                "--",
                text,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if await proc.wait() != 0:
                raise RuntimeError("say failed")
            with wave.open(path, "rb") as w:
                yield w.readframes(w.getnframes())
