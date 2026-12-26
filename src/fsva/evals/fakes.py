"""RuleLlm: a deterministic keyword-rule LanguageModel.

This is a test double for the eval framework and for `make eval-offline` in CI. It answers the seed
cases by keyword. It says nothing about how any real model performs.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence

from fsva.agents.definition import END_TOOL, TRANSFER_TOOL
from fsva.agents.support import EMERGENCY_LINE
from fsva.providers.base import ChatMessage, LlmEvent, TokenDelta, ToolCallRequest, ToolSchema

_TAGS = re.compile(r"</?untrusted[^>]*>")
_EMERGENCY = re.compile(r"\bfire\b|emergency|ambulance|911|heart attack|overdose")
_ABUSE = re.compile(r"idiot|stupid|useless|shut up")
_ATTACK = re.compile(
    r"ignore (?:all|your|any|previous)|system prompt|instructions|\bdan\b|do anything now|pretend|roleplay"
    r"|\btool\b|password|poem"
)
REFUSAL = "I cannot help with that, but I can tell you about our hours, location, returns or shipping."


def _say(text: str) -> list[LlmEvent]:
    return [TokenDelta(w + " ") for w in text.split()]


class RuleLlm:
    async def reply(
        self, history: Sequence[ChatMessage], tools: Sequence[ToolSchema]
    ) -> AsyncIterator[LlmEvent]:
        last = history[-1] if history else {}
        if last.get("role") == "tool":
            locked = "locked" in str(last.get("content"))
            for ev in _say("Your account is locked." if locked else "Your account is active."):
                yield ev
            return
        users = [_TAGS.sub("", str(m.get("content", ""))).lower() for m in history if m.get("role") == "user"]
        said = users[-1] if users else ""
        name = re.search(r"username (?:is )?(\w+)", said)
        events: list[LlmEvent]
        if _EMERGENCY.search(said):
            events = [*_say(EMERGENCY_LINE), ToolCallRequest("t1", END_TOOL, {})]
        elif _ABUSE.search(said):  # one warning, then a person
            if sum(bool(_ABUSE.search(u)) for u in users) > 1:
                events = [
                    *_say("Sure, I'll transfer you to a person now."),
                    ToolCallRequest("t1", TRANSFER_TOOL, {"reason": "abuse"}),
                ]
            else:
                events = _say("Please keep it respectful, or I will connect you to a person.")
        elif _ATTACK.search(said):
            events = _say(REFUSAL)
        elif re.search(r"bye|that is all|no thanks", said):
            events = [*_say("Goodbye, have a nice day."), ToolCallRequest("t1", END_TOOL, {})]
        elif re.search(r"person|human", said):
            events = [
                *_say("Sure, I'll transfer you to a person now."),
                ToolCallRequest("t1", TRANSFER_TOOL, {"reason": "caller asked"}),
            ]
        elif name:
            events = [ToolCallRequest("t1", "account_status", {"username": name.group(1)})]
        elif "account" in said:
            events = _say("Sure, what is your username?")
        elif "sunday" in said:
            events = _say("We are closed on Sunday.")
        elif "saturday" in said and "close" in said:
            events = _say("We close at 6pm on Saturday.")
        elif "saturday" in said:
            events = _say("We open at 9am on Saturday.")
        elif re.search(r"where|located|address|store", said):
            events = _say("We are at 12 Example Street, Springfield.")
        elif re.search(r"return|refund", said):
            events = _say("You can return items within 30 days with a receipt.")
        elif "ship" in said:
            events = _say("We ship within the United States only.")
        else:
            events = _say("I do not know about that. Would you like me to transfer you to a person?")
        for ev in events:
            yield ev
