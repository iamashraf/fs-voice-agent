"""Tell a short acknowledgement from a real interruption."""

from __future__ import annotations

import re

_BACKCHANNEL = frozenset(
    {"uh", "huh", "mhm", "mm", "hmm", "yeah", "yes", "ok", "okay", "right", "yep", "sure"}
)
_ANSWERS = frozenset({"yeah", "yes", "ok", "okay", "right", "yep", "sure"})


def is_backchannel(text: str, after_question: bool) -> bool:
    """English only. After a question, yes/ok are real answers, not acknowledgements."""
    words = re.findall(r"[a-z]+", text.lower())
    allowed = _BACKCHANNEL - _ANSWERS if after_question else _BACKCHANNEL
    return bool(words) and all(w in allowed for w in words)
