"""PlainReplyEngine: an async loop of LLM calls and tool calls. The default engine."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from fsva.agents.definition import END_TOOL, TRANSFER_TOOL, Agent, ToolContext, ToolSpec
from fsva.clock import Clock, with_timeout
from fsva.metrics.log import LOGGER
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


@dataclass
class _State:
    """Flags that last across the rounds of one reply."""

    spoke: bool = False
    acted: bool = False
    transferring: bool = False
    tools_off: bool = False
    reasked: bool = False
    done: bool = False  # a tool round ended the reply


@dataclass
class _Pass:
    """One LLM round. mode: "" first character not seen yet, "hold" raw-JSON-like text, "say" normal reply."""

    text: str = ""
    calls: list[ToolCallRequest] = field(default_factory=list)
    mode: str = ""


class PlainReplyEngine:
    def __init__(  # noqa: PLR0913  engine wiring with defaults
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
        self._abuse_warned = (
            False  # set when the warning is emitted: what the caller heard of it is irrelevant
        )

    async def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._agent.instructions}]
        messages += wrap_callers({"role": m.role, "content": m.content} for m in request.history)
        last = next((m.content for m in reversed(request.history) if m.role == "user"), "")
        fixed = self._precheck(request, last)
        if fixed is not None:
            for fx in fixed:
                yield fx
            return
        # offer only tools whose when= matches: a blocked call would cost a second LLM round
        schemas = self._schemas(last)
        st = _State()
        for _ in range(self._max):
            p = _Pass()
            async for ev in self._stream(messages, schemas, st, p):
                yield ev
            events, flow = self._settle(p, st, request)
            for ev in events:
                yield ev
            if flow == "stop":
                return
            if flow == "retry":
                continue
            async for ev in self._exec(p, messages, st, request):
                yield ev
            if st.done:
                return
        yield TextDelta(FALLBACK_LINE)  # every round was a tool call: never leave the caller in silence

    def _schemas(self, last: str) -> list[dict[str, Any]]:
        return [
            t.schema() for t in self._tools.values() if not t.when or re.search(t.when, last, re.IGNORECASE)
        ]

    def _precheck(self, request: ReplyRequest, last: str) -> list[ReplyEvent] | None:
        """Fixed replies for emergency and abuse, or None to go on to the model."""
        a = self._agent
        if a.emergency_when and a.emergency_line and re.search(a.emergency_when, last, re.IGNORECASE):
            log_reason(self._log, Reason.EMERGENCY, call_id=self._call_id, tool=END_TOOL)
            return [TextDelta(a.emergency_line), *_fixed(END_TOOL, CallAction("hangup"))]
        if a.abuse_when and a.abuse_warning_line and re.search(a.abuse_when, last, re.IGNORECASE):
            # The flag covers a warning the caller cut off (stored as a prefix, or not stored at all).
            # startswith, not ==: a fully heard warning may still end with [interrupted].
            warned = self._abuse_warned or any(
                m.role == "assistant" and m.content.strip().startswith(a.abuse_warning_line)
                for m in request.history
            )
            if not warned:
                log_reason(self._log, Reason.ABUSE_WARNED, call_id=self._call_id)
                self._abuse_warned = True
                return [TextDelta(a.abuse_warning_line)]
            if dest := a.destination(None):
                return [TextDelta(a.transfer_line), *_fixed(TRANSFER_TOOL, CallAction("transfer", dest))]
        return None

    async def _stream(
        self, messages: list[dict[str, Any]], schemas: list[dict[str, Any]], st: _State, p: _Pass
    ) -> AsyncIterator[ReplyEvent]:
        async for ev in self._llm.reply(messages, [] if st.acted or st.tools_off else schemas):
            if isinstance(ev, TokenDelta):
                p.text += ev.text
                if not p.mode and p.text.strip():
                    p.mode = "hold" if p.text.lstrip().startswith(_RAW_JSON_START) else "say"
                    ev = TokenDelta(p.text) if p.mode == "say" else ev  # catch up on leading blanks
                if p.mode == "say":
                    st.spoke = st.spoke or bool(ev.text.strip())
                    yield TextDelta(ev.text)
            elif isinstance(ev, ToolCallRequest) and not st.acted:
                p.calls.append(ev)

    def _after(self, st: _State) -> list[ReplyEvent] | None:
        """Closing events once a tool round ended the reply, or None to ask the model again."""
        if st.acted and st.spoke:
            return []  # speak then act: the line is already said
        if st.transferring:  # the model only called the tool: a fixed short line, no second model call
            return [TextDelta(self._agent.transfer_line)]
        return None

    def _settle(self, p: _Pass, st: _State, request: ReplyRequest) -> tuple[list[ReplyEvent], str]:
        """After the stream: events to send, then "go" run the calls, "retry" next round, "stop" end."""
        events: list[ReplyEvent] = []
        if p.mode == "hold":
            events, flow = self._held(p, st)
            if flow != "next":
                return events, flow
        if self._filter(p, st, request):
            return events, "retry"
        return events, "go" if p.calls else "stop"

    def _held(self, p: _Pass, st: _State) -> tuple[list[ReplyEvent], str]:
        """Settle held raw-JSON-like text. Flow: "next" go on, "retry" next round, "stop" end the reply."""
        parsed = _text_tool_calls(p.text)
        if parsed is None:  # not a tool call after all: say it
            st.spoke = True
            return [TextDelta(p.text)], "next"
        p.text = ""
        if not st.acted and not st.tools_off:
            p.calls = [
                ToolCallRequest(f"text-{i}", n, args)
                for i, (n, args) in enumerate(parsed)
                if n in self._tools
            ]
        if p.calls:
            return [], "next"
        # unknown tool or tools off: never speak it, ask once more in words only
        log_reason(self._log, Reason.MODEL_TEXT_TOOL_CALL, call_id=self._call_id)
        if st.reasked:
            return [TextDelta(self._agent.fallback_line)], "stop"
        st.reasked = st.tools_off = True
        return [], "retry"

    def _filter(self, p: _Pass, st: _State, request: ReplyRequest) -> bool:
        """Drop blocked calls. True means re-ask in words only."""
        kept = [c for c in p.calls if self._allowed(c, request)]
        if len(kept) < len(p.calls):  # a small model invented an argument: ignore the call
            p.calls = kept
            if not p.calls and not p.text.strip():
                st.tools_off = True  # re-ask in words only
                return True
        return False

    async def _exec(
        self, p: _Pass, messages: list[dict[str, Any]], st: _State, request: ReplyRequest
    ) -> AsyncIterator[ReplyEvent]:
        messages.append({"role": "assistant", "content": p.text, "tool_calls": [_wire(c) for c in p.calls]})
        for call in p.calls:
            yield ToolStarted(call.name, call.call_id)
            ok, result, action = await self._run(call, request)
            if ok and call.name == END_TOOL and (line := self._agent.emergency_line) and line in p.text:
                log_reason(self._log, Reason.EMERGENCY, call_id=self._call_id, tool=call.name)
            if action is not None:
                st.acted = True
                st.transferring = st.transferring or action.kind == "transfer"
                yield action
            yield ToolFinished(call.name, call.call_id, ok, result)
            messages.append({"role": "tool", "content": result, "tool_name": call.name})
        end = self._after(st)
        if end is not None:
            st.done = True
            for ev in end:
                yield ev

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
