"""The reconnect hold is derived per transport path from the link options FreeSWITCH is started with.
Nothing types the number twice: the Lua scripts, the table in fsva.hold and the gap fill must agree."""

from __future__ import annotations

import math
import re
from pathlib import Path

from fsva.hold import (
    EARSHOT_LINK,
    HOLD_MARGIN_S,
    HOLD_S_BY_PATH,
    gap_fill_max_frames,
    lua_link_options,
)
from fsva.session.session import SessionSettings
from fsva.transport.earshot import GAP_FILL_MAX_FRAMES
from fsva.worker.main import _settings
from fsva.worker.transports import EarshotTransport

SCRIPTS = Path(__file__).resolve().parents[2] / "freeswitch" / "scripts"
LUA = ("fsva_place.lua", "fsva_direct.lua")


def _link(name: str) -> dict[str, float]:
    return lua_link_options((SCRIPTS / name).read_text())


def test_the_earshot_hold_is_the_link_options_plus_the_margin_and_is_7_5_seconds() -> None:
    assert HOLD_S_BY_PATH["earshot"] == (
        EARSHOT_LINK["reconnect_deadline"]
        + EARSHOT_LINK["connect_timeout"]
        + EARSHOT_LINK["ping"]
        + HOLD_MARGIN_S
    )
    assert HOLD_S_BY_PATH["earshot"] == 7.5


def test_the_hold_is_not_below_the_floor_deadline_plus_connect_timeout_plus_two() -> None:
    floor = EARSHOT_LINK["reconnect_deadline"] + EARSHOT_LINK["connect_timeout"] + 2
    assert floor == 7 and HOLD_S_BY_PATH["earshot"] >= floor


def test_both_lua_scripts_start_earshot_with_the_options_the_table_was_derived_from() -> None:
    for name in LUA:
        assert _link(name) == EARSHOT_LINK, name


def test_the_two_scripts_agree_on_every_option_not_only_the_link_ones() -> None:
    def opts(name: str) -> dict[str, str]:
        keys = "proto|dtmf|vad|commands|connect_timeout|liveness|ping|reconnect_deadline"
        return dict(re.findall(rf"\b({keys})=([^\s\"]+)", (SCRIPTS / name).read_text()))

    assert opts("fsva_place.lua") == opts("fsva_direct.lua")


def test_the_parser_reads_the_options_of_a_start_line_and_refuses_one_with_a_missing_option() -> None:
    line = '"connect_timeout=2 liveness=5 ping=1 reconnect_deadline=3"'
    assert lua_link_options(line) == EARSHOT_LINK
    for broken in ("connect_timeout=2 ping=1", "reconnect_deadline=3 ping=1"):
        try:
            lua_link_options(f'"{broken}"')
        except ValueError:
            continue
        raise AssertionError(f"accepted {broken!r}")


def test_the_gap_fill_limit_is_the_hold_times_fifty_frames_rounded_up() -> None:
    assert gap_fill_max_frames(7.5) == 375
    assert gap_fill_max_frames(7.51) == 376  # 50 frames a second, never fewer than the hold
    assert GAP_FILL_MAX_FRAMES == math.ceil(HOLD_S_BY_PATH["earshot"] * 50) == 375


def test_the_session_holds_for_the_path_it_runs_on() -> None:
    assert EarshotTransport().hold_s == HOLD_S_BY_PATH["earshot"]
    assert SessionSettings().reconnect_hold_s == HOLD_S_BY_PATH["earshot"]


def test_the_worker_gives_each_session_the_hold_of_the_transport_it_runs_on() -> None:
    class Other(EarshotTransport):
        hold_s = 3.25

    assert _settings(Other(), False).reconnect_hold_s == 3.25
    assert _settings(EarshotTransport(), False).reconnect_hold_s == 7.5
