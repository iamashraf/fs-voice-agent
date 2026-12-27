"""Call actions a reply engine can ask for. Register a new kind here; the session looks it up by name."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from fsva.agents.definition import TRANSFER_TOOL, Agent
from fsva.reasons import Reason
from fsva.registry import Registry
from fsva.replies.base import CallAction


# The replies package may not import transport, so the control is a local protocol and end_reason a value.
class CallControl(Protocol):
    async def transfer(self, destination: str) -> None: ...

    async def hangup(self) -> None: ...


def _no_reason(action: CallAction, agent: Agent) -> tuple[Reason, dict[str, Any]] | None:
    return None


@dataclass(frozen=True)
class ActionSpec:
    run: Callable[[CallControl, str | None, Agent], Awaitable[None]]
    end_reason: str | None = None  # an EndReason value, set once run succeeds; None leaves HANGUP
    reason: Callable[[CallAction, Agent], tuple[Reason, dict[str, Any]] | None] = (
        _no_reason  # logged before run
    )
    on_refused_speak_goodbye: bool = False  # run raised: say goodbye and hang up instead of waiting


async def _transfer(control: CallControl, destination: str | None, agent: Agent) -> None:
    await control.transfer(destination or agent.fallback)


async def _hangup(control: CallControl, destination: str | None, agent: Agent) -> None:
    await control.hangup()


def _transfer_reason(action: CallAction, agent: Agent) -> tuple[Reason, dict[str, Any]]:
    if action.destination == agent.fallback:
        return Reason.WORKER_FALLBACK, {}
    return Reason.TRANSFER, {"tool": TRANSFER_TOOL}


ACTIONS: Registry[ActionSpec] = Registry("call action")
ACTIONS.register("transfer", ActionSpec(_transfer, "transferred", _transfer_reason, True))
ACTIONS.register("hangup", ActionSpec(_hangup))
