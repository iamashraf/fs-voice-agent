"""Why the code blocked a tool or ended a call. A closed set, logged as {"event": "reason"}: never caller text."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from fsva.metrics.log import log_event


class Reason(StrEnum):
    TOOL_BLOCKED_WHEN = "TOOL_BLOCKED_WHEN"  # the latest caller words did not match the tool's when= regex
    TOOL_BLOCKED_SPOKEN = "TOOL_BLOCKED_SPOKEN"  # a spoken= argument was not said aloud by the caller
    CALL_CAP = "CALL_CAP"  # max_agent_s reached: goodbye and hang up
    NO_ANSWER = "NO_ANSWER"  # the caller stayed silent through every "are you still there?"
    CONNECTION_LOST = "CONNECTION_LOST"  # audio stayed down longer than the reconnect hold
    WORKER_FALLBACK = "WORKER_FALLBACK"  # a provider failed: the caller goes to the fallback extension
    DRAIN_TRANSFER = "DRAIN_TRANSFER"  # the worker is shutting down: the call goes to the fallback extension
    NO_CAPACITY = "NO_CAPACITY"  # the dispatcher answered 503: no worker has room
    ESL_KEY_REJECTED = (
        "ESL_KEY_REJECTED"  # a peer on the ESL port sent no key or a wrong one: closed, nothing sent
    )
    TRANSFER = "TRANSFER"  # the agent handed the call to a person
    EMERGENCY = "EMERGENCY"  # the agent said the emergency line and ended the call
    ABUSE_WARNED = "ABUSE_WARNED"  # the caller was abusive: the agent gave its one fixed warning
    MODEL_TEXT_TOOL_CALL = (
        "MODEL_TEXT_TOOL_CALL"  # the model wrote a tool call as text for an unknown or disabled tool
    )


def log_reason(log: logging.Logger, reason: Reason, **fields: Any) -> None:
    log_event(log, "reason", reason=reason.value, **fields)
