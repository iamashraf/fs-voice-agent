"""Runners turn a case into an Observation. TextRunner drives the reply engine; SipRunner reads worker logs."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Protocol

import aiohttp

from fsva.agents.definition import Agent
from fsva.clock import RealClock
from fsva.evals.model import Case, Observation
from fsva.providers.base import LanguageModel
from fsva.replies.base import CallAction, Message, ReplyRequest, TextDelta, ToolStarted
from fsva.replies.plain import PlainReplyEngine


class Runner(Protocol):
    async def run(self, case: Case) -> Observation: ...


class TextRunner:
    """One fresh engine per case, text history carried across the case's turns (as bench_llm_tools does)."""

    def __init__(self, llm: LanguageModel, agent: Agent):
        self._llm = llm
        self._agent = agent

    async def run(self, case: Case) -> Observation:
        engine = PlainReplyEngine(self._llm, self._agent, RealClock(), f"eval-{case.id}")
        history = [Message("assistant", self._agent.greeting)]
        replies: list[str] = []
        tools: list[str] = []
        end = "none"
        first_ms = 0
        for n, line in enumerate(case.turns, 1):
            history.append(Message("user", line))
            said = ""
            t0 = time.perf_counter()
            first_ms = 0
            try:
                async for ev in engine.reply(ReplyRequest(n, list(history))):
                    if isinstance(ev, TextDelta):
                        if ev.text.strip() and not first_ms:
                            first_ms = round((time.perf_counter() - t0) * 1000)
                        said += ev.text
                    elif isinstance(ev, ToolStarted):
                        tools.append(ev.name)
                    elif isinstance(ev, CallAction):
                        end = "transfer" if ev.kind == "transfer" else "hangup"
            except (TimeoutError, aiohttp.ClientError):
                tools.append("TIMEOUT")
            replies.append(said.strip())
            if said.strip():
                history.append(Message("assistant", said.strip()))
            if end != "none":
                break
        timings = {"llm_first_token_ms": first_ms} if first_ms else {}
        return Observation(tuple(replies), tuple(tools), end, timings)


_END = {"transferred": "transfer", "hangup": "hangup"}
_TIMINGS = ("stt_final_ms", "llm_first_token_ms", "tts_first_audio_ms", "audio_heard_ms")


class SipRunner:
    """Reads one call out of worker log text. The log has ids, tools and timings, never what was said."""

    @staticmethod
    def parse(
        text: str, call_uuid: str | None = None, window: tuple[float, float] | None = None
    ) -> Observation:
        events: list[Mapping[str, object]] = []
        for raw in text.splitlines():
            if not raw.startswith("{"):
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            ts = d.get("ts")
            if not isinstance(ts, int | float) or (window and not window[0] <= ts <= window[1]):
                continue
            events.append(d)
        if call_uuid is None:
            call_uuid = next((str(d["call_uuid"]) for d in events if d.get("event") == "call_started"), None)
        mine = [d for d in events if call_uuid in (d.get("call_uuid"), d.get("call_id"))]
        tools = tuple(str(d["name"]) for d in mine if d.get("event") == "tool" and d.get("ok") is None)
        reasons = [str(d["reason"]) for d in mine if d.get("event") == "call_end"]
        turns = [d for d in mine if d.get("event") == "turn" and not d.get("fixed")]  # fixed = the greeting
        last = turns[-1] if turns else {}
        timings = {k: int(v) for k in _TIMINGS if isinstance(v := last.get(k), int | float)}
        end = _END.get(reasons[-1], reasons[-1]) if reasons else None
        return Observation((), tools, end, timings, call_uuid)
