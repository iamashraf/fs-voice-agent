"""Agent definition: instructions, greeting, transfer names, tools (spec section 5)."""

from __future__ import annotations

import hashlib
import inspect
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, get_type_hints

from fsva.registry import MAX_NAME
from fsva.replies.untrusted import UNTRUSTED_PREAMBLE

ToolFn = Callable[..., Awaitable[str]]

_JSON_TYPES: dict[Any, str] = {str: "string", int: "integer", float: "number", bool: "boolean"}


@dataclass(frozen=True)
class ToolContext:
    call_id: str
    agent: str
    state: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Mapping[str, Any]
    fn: ToolFn | None  # None for built-ins the engine turns into call actions
    timeout_s: float
    spoken: tuple[
        str, ...
    ] = ()  # string args the caller must have said aloud, else the engine drops the call
    when: str | None = None  # regex the latest caller message must match, else the engine drops the call

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }


def spec_from_function(
    fn: ToolFn, timeout_s: float, spoken: tuple[str, ...] = (), when: str | None = None
) -> ToolSpec:
    """Name, docstring and type hints become what the model sees. First parameter is the ToolContext."""
    hints = get_type_hints(fn)
    params = list(inspect.signature(fn).parameters.values())[1:]
    props = {p.name: {"type": _JSON_TYPES.get(hints.get(p.name), "string")} for p in params}
    required = [p.name for p in params if p.default is inspect.Parameter.empty]
    return ToolSpec(
        name=fn.__name__,
        description=inspect.getdoc(fn) or fn.__name__,
        parameters={"type": "object", "properties": props, "required": required},
        fn=fn,
        timeout_s=timeout_s,
        spoken=spoken,
        when=when,
    )


TRANSFER_TOOL = "transfer_to_person"
END_TOOL = "end_call"
TRANSFER_LINE = "Sure, I'll transfer you to a person now."
FALLBACK_TARGET_DEFAULT = "fsva_to_fallback"
TRANSFER_TARGET_DEFAULT = "fsva_to_support"
FALLBACK_LINE_DEFAULT = "Sorry, I did not catch that. Could you say it again?"


def _target(var: str, default: str) -> str:
    """A dialplan extension from the environment: one token of letters, digits and underscores."""
    value = os.environ.get(var, default)
    if len(value) > MAX_NAME or not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise SystemExit(f"{var}: must be 1 to {MAX_NAME} letters, digits and underscores only")
    return value


def transfer_target() -> str:
    """Dialplan extension for the human transfer; FSVA_TRANSFER_TARGET overrides it."""
    return _target("FSVA_TRANSFER_TARGET", TRANSFER_TARGET_DEFAULT)


def fallback_target() -> str:
    """Dialplan extension for the safe fallback; FSVA_FALLBACK_TARGET overrides it."""
    return _target("FSVA_FALLBACK_TARGET", FALLBACK_TARGET_DEFAULT)


class Agent:
    def __init__(  # noqa: PLR0913  agent config: every field is an optional keyword
        self,
        name: str,
        instructions: str,
        greeting: str,
        voice: str = "default",
        transfer_to: Mapping[str, str] | None = None,
        engine: Any = "plain",
        fallback: str | None = None,
        when: Mapping[str, str] | None = None,
        transfer_line: str = TRANSFER_LINE,
        emergency_line: str | None = None,
        fallback_line: str = FALLBACK_LINE_DEFAULT,
        emergency_when: str | None = None,
        abuse_when: str | None = None,
        abuse_warning_line: str | None = None,
    ):
        self.name = name
        self.instructions = f"{instructions}\n{UNTRUSTED_PREAMBLE}"
        self.greeting = greeting
        self.voice = voice
        self.transfer_to = dict(transfer_to or {})
        self.engine = engine
        self.fallback = fallback or fallback_target()
        self.transfer_line = transfer_line  # said when the model asks for a transfer but says nothing itself
        self.emergency_line = (
            emergency_line  # if the model says it and calls end_call, the engine logs EMERGENCY
        )
        self.emergency_when = (
            emergency_when  # regex on the latest caller message: say emergency_line and hang up, no LLM
        )
        self.abuse_when = (
            abuse_when  # regex: first match gets abuse_warning_line, a later one transfers, no LLM
        )
        self.abuse_warning_line = abuse_warning_line
        self.fallback_line = fallback_line  # said when the model writes a tool call as text twice
        self.when = dict(when or {})  # tool name -> regex on the latest caller message
        self._tools: dict[str, ToolSpec] = {}

    @property
    def prompt_version(self) -> str:
        """Names the exact instructions a call or an eval ran with."""
        return hashlib.sha256(self.instructions.encode()).hexdigest()[:12]

    def tool(self, timeout_s: float = 5.0, spoken: tuple[str, ...] = ()) -> Callable[[ToolFn], ToolFn]:
        def register(fn: ToolFn) -> ToolFn:
            self._tools[fn.__name__] = spec_from_function(fn, timeout_s, spoken, self.when.get(fn.__name__))
            return fn

        return register

    @property
    def tools(self) -> list[ToolSpec]:
        return self.builtin_tools() + list(self._tools.values())

    def builtin_tools(self) -> list[ToolSpec]:
        out = [
            ToolSpec(
                END_TOOL,
                "End the call. Say goodbye first.",
                {"type": "object", "properties": {}, "required": []},
                None,
                2.0,
                when=self.when.get(END_TOOL),
            )
        ]
        if self.transfer_to:
            names = sorted(self.transfer_to)
            props: dict[str, Any] = {"reason": {"type": "string"}}
            required = ["reason"]
            if len(names) > 1:
                props["destination"] = {"type": "string", "enum": names}
                required.append("destination")
            desc = (
                "Only when the caller asks for a person or human. Tell the caller first. Destinations: "
                + ", ".join(names)
            )
            out.insert(
                0,
                ToolSpec(
                    TRANSFER_TOOL,
                    desc,
                    {"type": "object", "properties": props, "required": required},
                    None,
                    2.0,
                    when=self.when.get(TRANSFER_TOOL),
                ),
            )
        return out

    def destination(self, name: str | None) -> str | None:
        """Model picks a NAME from config; only configured names map to a dialplan extension."""
        if name is None and len(self.transfer_to) == 1:
            return next(iter(self.transfer_to.values()))
        return self.transfer_to.get(name or "")
