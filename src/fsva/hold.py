"""How long a session waits for its audio link to come back.

The hold belongs to a transport instance, so to a worker process, not to a call. If one worker ever serves two
transports at once, the session needs its own call's value (or the larger of the two).

Each transport computes its hold from its own link dict, so no path name is typed twice. For earshot a test reads
the real start command in both Lua scripts and fails if it differs from EARSHOT_LINK. A new transport (the
voxbridge profile) adds its own dict. Its numbers come from a document and a measurement in the module's repo,
so nothing in this repo checks them: say where they come from in a comment next to the dict."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

FRAMES_PER_S = 50  # 20 ms frames
HOLD_MARGIN_S = 1.5  # slack on top of the derived time
# One back-off between connect attempts in mod_earshot. UNCONFIRMED: taken from the module's behaviour, the
# source (es_ws.c) was not read. The live deadair rows are the real proof.
RETRY_WAIT_S = 1.0

# mod_earshot start options in freeswitch/scripts/fsva_place.lua and fsva_direct.lua: how long it keeps trying to
# reconnect and how long one connect may take. ping and liveness are start options too, but do not change this.
EARSHOT_LINK = {"reconnect_deadline": 3.0, "connect_timeout": 2.0}

_START = {  # the statement that holds the start options, per script
    "fsva_place.lua": re.compile(r"START_OPTS\s*=.*?(?:\n\s*\n|\Z)", re.S),
    "fsva_direct.lua": re.compile(r'executeString\(\s*"earshot "[^\n]*?start.*?\bor\s*""', re.S),
}


def hold_s(link: Mapping[str, float]) -> float:
    """Seconds to wait for a lost audio link: it may retry for the deadline, one connect may take its timeout,
    one back-off may follow, and a margin."""
    return link["reconnect_deadline"] + link["connect_timeout"] + RETRY_WAIT_S + HOLD_MARGIN_S


EARSHOT_HOLD_S = hold_s(EARSHOT_LINK)
DEFAULT_HOLD_S = EARSHOT_HOLD_S  # a default for tests and a session built without a transport; the worker always passes its own


def gap_fill_max_frames(seconds: float) -> int:
    """Silence frames the transport may insert for a gap: the hold, rounded up."""
    return math.ceil(round(seconds * FRAMES_PER_S, 6))


def _without_comments(text: str) -> str:
    # Handles line comments and level-0 block comments (--[[ ]]) only. Not handled: --[==[ ]==] blocks and a "--"
    # inside a string. None exist in the two scripts today; the real-script tests would fail if one appeared.
    return re.sub(r"--[^\n]*", "", re.sub(r"--\[\[.*?\]\]", "", text, flags=re.S))


def _start_command(script: str, text: str) -> tuple[str, str]:
    code = _without_comments(text)
    found = _START[script].search(code) if script in _START else None
    if found is None:
        raise ValueError(f"no start command found in {script}")
    return code, found.group(0)


def start_line_options(script: str, text: str) -> dict[str, str]:
    """Every key=value option in the script's start command, comments left out."""
    return dict(re.findall(r'\b(\w+)=([^\s"]+)', _start_command(script, text)[1]))


def lua_link_options(script: str, text: str) -> dict[str, float]:
    """The link options of the script's start command. One that is missing from the command, or that appears
    more than once in the file (a stale second string), is an error."""
    code, command = _start_command(script, text)
    found: dict[str, float] = {}
    for key in EARSHOT_LINK:
        pattern = rf"\b{key}=(\d+(?:\.\d+)?)"
        in_command = re.findall(pattern, command)
        if not in_command:
            raise ValueError(f"{key} is missing from the start command in {script}")
        if len(re.findall(pattern, code)) != 1:
            raise ValueError(f"{key} appears more than once in {script}")
        found[key] = float(in_command[0])
    return found
