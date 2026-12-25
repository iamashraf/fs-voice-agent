"""Turn a heard position into heard text (spec section 7: remember only what was heard)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

INTERRUPTED = "[interrupted]"


@dataclass(frozen=True)
class SpokenSentence:
    text: str
    duration_ms: int
    heard_ms: int


def heard_text(sentences: Sequence[SpokenSentence]) -> tuple[str, bool]:
    """Whole sentences that played fully, then words of the partial one in proportion to time played."""
    parts: list[str] = []
    for s in sentences:
        if s.heard_ms >= s.duration_ms:
            parts.append(s.text)
            continue
        words = s.text.split()
        keep = int(len(words) * max(s.heard_ms, 0) / s.duration_ms) if s.duration_ms else 0
        if keep:
            parts.append(" ".join(words[:keep]))
        return " ".join(parts), False
    return " ".join(parts), True
