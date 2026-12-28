"""How long a session waits for its audio link to come back, per transport path.

The number is derived from the link options FreeSWITCH starts the audio with, never typed twice. A test reads both
Lua scripts and fails when they differ from EARSHOT_LINK. Add an entry to HOLD_S_BY_PATH for each new path."""

from __future__ import annotations

import math
import re

FRAMES_PER_S = 50  # 20 ms frames
HOLD_MARGIN_S = 1.5  # one more retry wait plus slack

# mod_earshot options in freeswitch/scripts/fsva_place.lua and fsva_direct.lua: the longest it keeps
# trying to reconnect, how long one connect may take, and the ping gap that finds a dead link.
EARSHOT_LINK = {"reconnect_deadline": 3.0, "connect_timeout": 2.0, "ping": 1.0}

HOLD_S_BY_PATH = {"earshot": sum(EARSHOT_LINK.values()) + HOLD_MARGIN_S}


def gap_fill_max_frames(hold_s: float) -> int:
    """Silence frames the transport may insert for a gap: the hold, rounded up."""
    return math.ceil(round(hold_s * FRAMES_PER_S, 6))


def lua_link_options(text: str) -> dict[str, float]:
    """The link options of an earshot start line in a Lua script. A missing or conflicting one is an error."""
    found: dict[str, float] = {}
    for key, value in re.findall(r"\b(reconnect_deadline|connect_timeout|ping)=(\d+(?:\.\d+)?)", text):
        if found.setdefault(key, float(value)) != float(value):
            raise ValueError(f"{key} is set twice with different values")
    missing = set(EARSHOT_LINK) - set(found)
    if missing:
        raise ValueError(f"missing link options: {sorted(missing)}")
    return found
