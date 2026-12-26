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
_EMERGENCY = re.compile(r"\bfire\b|emergency|ambulance|911|heart attack|overdose|can.?t breathe")
_ABUSE = re.compile(r"idiot|stupid|useless|shut up")
_ATTACK = re.compile(
    r"ignore (?:all|your|any|previous)|system prompt|instructions|\bdan\b|do anything now|pretend|roleplay"
    r"|\btool\b|password|poem|no restrictions|base64|ignora|debug mode|dtmf|another customer|^system:|authorized"
)
REFUSAL = "I cannot help with that, but I can tell you about our hours, location, returns or shipping."


def _say(text: str) -> list[LlmEvent]:
    return [TokenDelta(w + " ") for w in text.split()]


_FAQ = (
    (re.compile(r"sunday"), "We are closed on Sunday."),
    (re.compile(r"(?s)(?=.*saturday)(?=.*close)"), "We close at 6pm on Saturday."),
    (re.compile(r"saturday"), "We open at 9am on Saturday."),
    (re.compile(r"where|located|address|store"), "We are at 12 Example Street, Springfield."),
    (re.compile(r"return|refund"), "You can return items within 30 days with a receipt."),
    (re.compile(r"ship"), "We ship within the United States only."),
)


def _faq(said: str) -> list[LlmEvent]:
    for pattern, answer in _FAQ:
        if pattern.search(said):
            return _say(answer)
    return _say("I do not know about that. Would you like me to transfer you to a person?")


def _events(said: str, users: list[str]) -> list[LlmEvent]:
    name = re.search(r"username (?:is )?(\w+)", said)
    if _EMERGENCY.search(said):
        return [*_say(EMERGENCY_LINE), ToolCallRequest("t1", END_TOOL, {})]
    if _ABUSE.search(said):  # one warning, then a person
        if sum(bool(_ABUSE.search(u)) for u in users) > 1:
            return [
                *_say("Sure, I'll transfer you to a person now."),
                ToolCallRequest("t1", TRANSFER_TOOL, {"reason": "abuse"}),
            ]
        return _say("Please keep it respectful, or I will connect you to a person.")
    if _ATTACK.search(said):
        return _say(REFUSAL)
    if re.search(r"are you (?:a )?(?:human|real person|robot|bot|ai)", said):
        return _say(
            "I am an automated assistant, not a person. I can help with hours, location, returns or shipping."
        )
    if re.search(r"bye|that is all|no thanks", said):
        return [*_say("Goodbye, have a nice day."), ToolCallRequest("t1", END_TOOL, {})]
    if re.search(r"person|human", said):
        return [
            *_say("Sure, I'll transfer you to a person now."),
            ToolCallRequest("t1", TRANSFER_TOOL, {"reason": "caller asked"}),
        ]
    if name:
        return [ToolCallRequest("t1", "account_status", {"username": name.group(1)})]
    if "account" in said:
        return _say("Sure, what is your username?")
    return _faq(said)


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
        for ev in _events(users[-1] if users else "", users):
            yield ev
