"""Call actions a reply engine can ask for. Register a new kind here; the session looks it up by name."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from fsva.agents.definition import TRANSFER_TOOL, Agent
from fsva.metrics.log import LOGGER, log_event
from fsva.reasons import Reason
from fsva.registry import Registry
from fsva.replies.base import CallAction


# The replies package may not import transport, so the control is a local protocol and end_reason a value.
class CallControl(Protocol):
    async def transfer(self, destination: str) -> None: ...

    async def hangup(self) -> None: ...


def _no_reason(action: CallAction, agent: Agent) -> tuple[Reason, dict[str, Any]] | None:
    return None


END_REASONS = ("hangup", "transferred", "lost", "error")  # EndReason values; a test keeps them equal


@dataclass(frozen=True)
class ActionSpec:
    run: Callable[[CallControl, str | None, Agent], Awaitable[None]]
    end_reason: str | None = None  # an EndReason value, set once run succeeds; None leaves HANGUP
    reason: Callable[[CallAction, Agent], tuple[Reason, dict[str, Any]] | None] = (
        _no_reason  # logged before run
    )
    on_refused_speak_goodbye: bool = False  # run raised: say goodbye and hang up instead of waiting

    def __post_init__(self) -> None:  # at registration, so a typo never surfaces after run succeeded
        if self.end_reason is not None and self.end_reason not in END_REASONS:
            raise ValueError(f"end_reason must be one of {', '.join(END_REASONS)}")


def allowed_destination(destination: str | None, agent: Agent) -> str | None:
    """The destination if it is one of the agent's configured targets, else None. The model's output is not trusted."""
    return destination if destination in {*agent.transfer_to.values(), agent.fallback} else None


async def _transfer(control: CallControl, destination: str | None, agent: Agent) -> None:
    allowed = allowed_destination(destination, agent)
    if destination is not None and allowed is None:
        log_event(logging.getLogger(LOGGER), "transfer_destination_refused")  # never the value
    await control.transfer(allowed or agent.fallback)


async def _hangup(control: CallControl, destination: str | None, agent: Agent) -> None:
    await control.hangup()


def _transfer_reason(action: CallAction, agent: Agent) -> tuple[Reason, dict[str, Any]]:
    if action.destination == agent.fallback:
        return Reason.WORKER_FALLBACK, {}
    return Reason.TRANSFER, {"tool": TRANSFER_TOOL}


ACTIONS: Registry[ActionSpec] = Registry("call action")
ACTIONS.register("transfer", ActionSpec(_transfer, "transferred", _transfer_reason, True))
ACTIONS.register("hangup", ActionSpec(_hangup))


def spec_for(kind: str) -> ActionSpec:
    """The registered spec; an unknown kind gets one that hangs up, then fails, so the call is never left open."""
    if kind in ACTIONS.names():
        return ACTIONS.get(kind)

    async def hang_up(control: CallControl, destination: str | None, agent: Agent) -> None:
        await control.hangup()
        raise ValueError(f"unknown call action {kind!r}")

    return ActionSpec(hang_up)
