"""Agent definition: instructions, greeting, transfer names, tools (spec section 5)."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, get_type_hints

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

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }


def spec_from_function(fn: ToolFn, timeout_s: float) -> ToolSpec:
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
    )


TRANSFER_TOOL = "transfer_to_person"
END_TOOL = "end_call"


class Agent:
    def __init__(
        self,
        name: str,
        instructions: str,
        greeting: str,
        voice: str = "default",
        transfer_to: Mapping[str, str] | None = None,
        engine: Any = "plain",
        fallback: str = "fsva_to_fallback",
    ):
        self.name = name
        self.instructions = instructions
        self.greeting = greeting
        self.voice = voice
        self.transfer_to = dict(transfer_to or {})
        self.engine = engine
        self.fallback = fallback
        self._tools: dict[str, ToolSpec] = {}

    def tool(self, timeout_s: float = 5.0) -> Callable[[ToolFn], ToolFn]:
        def register(fn: ToolFn) -> ToolFn:
            self._tools[fn.__name__] = spec_from_function(fn, timeout_s)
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
            )
        ]
        if self.transfer_to:
            names = sorted(self.transfer_to)
            props: dict[str, Any] = {"reason": {"type": "string"}}
            required = ["reason"]
            if len(names) > 1:
                props["destination"] = {"type": "string", "enum": names}
                required.append("destination")
            desc = "Hand the caller to a person. Tell the caller first. Destinations: " + ", ".join(names)
            out.insert(
                0,
                ToolSpec(
                    TRANSFER_TOOL,
                    desc,
                    {"type": "object", "properties": props, "required": required},
                    None,
                    2.0,
                ),
            )
        return out

    def destination(self, name: str | None) -> str | None:
        """Model picks a NAME from config; only configured names map to a dialplan extension."""
        if name is None and len(self.transfer_to) == 1:
            return next(iter(self.transfer_to.values()))
        return self.transfer_to.get(name or "")
