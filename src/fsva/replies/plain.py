"""PlainReplyEngine: an async loop of LLM calls and tool calls. The default engine."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

from fsva.agents.definition import END_TOOL, TRANSFER_TOOL, Agent, ToolContext, ToolSpec
from fsva.clock import Clock, with_timeout
from fsva.metrics.log import LOGGER
from fsva.providers.base import LanguageModel, TokenDelta, ToolCallRequest
from fsva.reasons import Reason, log_reason
from fsva.replies.base import CallAction, ReplyEvent, ReplyRequest, TextDelta, ToolFinished, ToolStarted
from fsva.replies.untrusted import wrap_callers

FALLBACK_LINE = "Sorry, I could not finish that. Could you say it again?"


class PlainReplyEngine:
    def __init__(
        self,
        llm: LanguageModel,
        agent: Agent,
        clock: Clock,
        call_id: str,
        max_llm_calls: int = 4,
        logger: logging.Logger | None = None,
    ):
        self._llm = llm
        self._agent = agent
        self._clock = clock
        self._call_id = call_id
        self._max = max_llm_calls
        self._log = logger or logging.getLogger(LOGGER + ".replies")
        self._tools = {t.name: t for t in agent.tools}

    async def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._agent.instructions}]
        messages += wrap_callers({"role": m.role, "content": m.content} for m in request.history)
        schemas = [t.schema() for t in self._tools.values()]
        spoke = False
        acted = False
        transferring = False
        tools_off = False
        for _ in range(self._max):
            text, calls = "", []
            async for ev in self._llm.reply(messages, [] if acted or tools_off else schemas):
                if isinstance(ev, TokenDelta):
                    text += ev.text
                    spoke = spoke or bool(ev.text.strip())
                    yield TextDelta(ev.text)
                elif isinstance(ev, ToolCallRequest) and not acted:
                    calls.append(ev)
            kept = [c for c in calls if self._allowed(c, request)]
            if len(kept) < len(calls):  # a small model invented an argument: ignore the call
                calls = kept
                if not calls and not text.strip():
                    tools_off = True  # re-ask in words only
                    continue
            if not calls:
                return
            messages.append({"role": "assistant", "content": text, "tool_calls": [_wire(c) for c in calls]})
            for call in calls:
                yield ToolStarted(call.name, call.call_id)
                ok, result, action = await self._run(call, request)
                if ok and call.name == END_TOOL and (line := self._agent.emergency_line) and line in text:
                    log_reason(self._log, Reason.EMERGENCY, call_id=self._call_id, tool=call.name)
                if action is not None:
                    acted = True
                    transferring = transferring or action.kind == "transfer"
                    yield action
                yield ToolFinished(call.name, call.call_id, ok, result)
                messages.append({"role": "tool", "content": result, "tool_name": call.name})
            if acted and spoke:
                return  # speak then act: the line is already said
            if transferring:  # the model only called the tool: a fixed short line, no second model call
                yield TextDelta(self._agent.transfer_line)
                return
        yield TextDelta(FALLBACK_LINE)  # every round was a tool call: never leave the caller in silence

    def _allowed(self, call: ToolCallRequest, request: ReplyRequest) -> bool:
        why = self._blocked(call, request)
        if why is not None:
            log_reason(self._log, why, call_id=self._call_id, tool=call.name)
        return why is None

    def _blocked(self, call: ToolCallRequest, request: ReplyRequest) -> Reason | None:
        spec = self._tools.get(call.name)
        last = next((m.content for m in reversed(request.history) if m.role == "user"), "")
        if spec and spec.when and not re.search(spec.when, last, re.IGNORECASE):
            return Reason.TOOL_BLOCKED_WHEN
        said = " ".join(m.content.lower() for m in request.history if m.role == "user")
        for arg in spec.spoken if spec else ():
            value = str(call.arguments.get(arg) or "").strip().lower()
            if not value or value not in said:
                return Reason.TOOL_BLOCKED_SPOKEN
        return None

    async def _run(self, call: ToolCallRequest, request: ReplyRequest) -> tuple[bool, str, CallAction | None]:
        spec: ToolSpec | None = self._tools.get(call.name)
        if spec is None:
            return False, f"error: no tool named {call.name}", None
        if call.name == TRANSFER_TOOL:
            dest = self._agent.destination(call.arguments.get("destination"))
            if dest is None:
                return False, "error: unknown destination", None
            return (
                True,
                "ok: the caller will be transferred after your last sentence",
                CallAction("transfer", dest),
            )
        if call.name == END_TOOL:
            return True, "ok: the call ends after your last sentence", CallAction("hangup")
        assert spec.fn is not None
        ctx = ToolContext(self._call_id, self._agent.name, request.state)
        try:
            result = await with_timeout(self._clock, spec.fn(ctx, **dict(call.arguments)), spec.timeout_s)
            return True, str(result), None
        except TimeoutError:
            return False, f"error: {call.name} timed out; tell the caller it is not available right now", None
        except Exception as e:  # tool bugs or bad arguments: the model tells the caller
            return False, f"error: {call.name} failed ({type(e).__name__}); tell the caller", None


def _wire(call: ToolCallRequest) -> dict[str, Any]:
    return {
        "id": call.call_id,
        "function": {"name": call.name, "arguments": json.loads(json.dumps(dict(call.arguments)))},
    }
