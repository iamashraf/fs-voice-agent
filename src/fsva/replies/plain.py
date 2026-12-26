"""PlainReplyEngine: an async loop of LLM calls and tool calls. The default engine."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

from fsva.agents.definition import END_TOOL, TRANSFER_TOOL, Agent, ToolContext, ToolSpec
from fsva.clock import Clock, with_timeout
from fsva.metrics.log import LOGGER, log_event
from fsva.providers.base import LanguageModel, TokenDelta, ToolCallRequest
from fsva.reasons import Reason, log_reason
from fsva.replies.base import CallAction, ReplyEvent, ReplyRequest, TextDelta, ToolFinished, ToolStarted
from fsva.replies.untrusted import wrap_callers

FALLBACK_LINE = "Sorry, I could not finish that. Could you say it again?"
_RAW_JSON_START = (
    "{",
    "[",
    "`",
)  # a reply that starts like this is held back until we know it is not a tool call
_TEXT_TOOL_REASON = (
    "MODEL_TEXT_TOOL_CALL"  # shortcut: not in the closed Reason enum, move it there when allowed
)


def _text_tool_calls(text: str) -> list[tuple[str, dict[str, Any]]] | None:
    """Tool calls a model wrote as plain text ({"name": .., "parameters"|"arguments": ..}), or None if it is not one."""
    body = re.sub(r"^```\w*", "", text.strip()).lstrip()
    try:
        obj, _ = json.JSONDecoder().raw_decode(body)  # trailing prose after the JSON is ignored
    except ValueError:
        return None
    out: list[tuple[str, dict[str, Any]]] = []
    for item in obj if isinstance(obj, list) else [obj]:
        if not isinstance(item, dict):
            return None
        fn = item.get("function")
        spec = fn if isinstance(fn, dict) else item
        name = spec.get("name") or (fn if isinstance(fn, str) else None)
        args = spec.get("parameters", spec.get("arguments"))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return None
        if not isinstance(name, str) or not isinstance(args, dict):
            return None
        out.append((name, args))
    return out or None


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
        last = next((m.content for m in reversed(request.history) if m.role == "user"), "")
        a = self._agent
        if a.emergency_when and a.emergency_line and re.search(a.emergency_when, last, re.IGNORECASE):
            log_reason(self._log, Reason.EMERGENCY, call_id=self._call_id, tool=END_TOOL)
            yield TextDelta(a.emergency_line)
            for fx in _fixed(END_TOOL, CallAction("hangup")):
                yield fx
            return
        if a.abuse_when and a.abuse_warning_line and re.search(a.abuse_when, last, re.IGNORECASE):
            # startswith, not ==: the stored text may end with [interrupted]
            warned = any(
                m.role == "assistant" and m.content.strip().startswith(a.abuse_warning_line)
                for m in request.history
            )
            if not warned:
                log_reason(self._log, Reason.ABUSE_WARNED, call_id=self._call_id)
                yield TextDelta(a.abuse_warning_line)
                return
            if dest := a.destination(None):
                yield TextDelta(a.transfer_line)
                for fx in _fixed(TRANSFER_TOOL, CallAction("transfer", dest)):
                    yield fx
                return
        # offer only tools whose when= matches: a blocked call would cost a second LLM round
        schemas = [
            t.schema() for t in self._tools.values() if not t.when or re.search(t.when, last, re.IGNORECASE)
        ]
        spoke = False
        acted = False
        transferring = False
        tools_off = False
        reasked = False
        for _ in range(self._max):
            text, calls = "", []
            mode = ""  # "" first character not seen yet, "hold" raw-JSON-like text, "say" normal reply
            async for ev in self._llm.reply(messages, [] if acted or tools_off else schemas):
                if isinstance(ev, TokenDelta):
                    text += ev.text
                    if not mode and text.strip():
                        mode = "hold" if text.lstrip().startswith(_RAW_JSON_START) else "say"
                        ev = TokenDelta(text) if mode == "say" else ev  # catch up on leading blanks
                    if mode == "say":
                        spoke = spoke or bool(ev.text.strip())
                        yield TextDelta(ev.text)
                elif isinstance(ev, ToolCallRequest) and not acted:
                    calls.append(ev)
            if mode == "hold":
                parsed = _text_tool_calls(text)
                if parsed is None:  # not a tool call after all: say it
                    spoke = True
                    yield TextDelta(text)
                else:
                    text = ""
                    if not acted and not tools_off:
                        calls = [
                            ToolCallRequest(f"text-{i}", n, a)
                            for i, (n, a) in enumerate(parsed)
                            if n in self._tools
                        ]
                    if not calls:  # unknown tool or tools off: never speak it, ask once more in words only
                        log_event(self._log, "reason", reason=_TEXT_TOOL_REASON, call_id=self._call_id)
                        if reasked:
                            yield TextDelta(self._agent.fallback_line)
                            return
                        reasked = tools_off = True
                        continue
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


def _fixed(tool: str, action: CallAction) -> list[ReplyEvent]:
    """The events of a tool call the engine made itself, so evals and logs see it like a model call."""
    return [ToolStarted(tool, "fixed"), action, ToolFinished(tool, "fixed", True, "ok")]


def _wire(call: ToolCallRequest) -> dict[str, Any]:
    return {
        "id": call.call_id,
        "function": {"name": call.name, "arguments": json.loads(json.dumps(dict(call.arguments)))},
    }
