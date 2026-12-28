"""The reconnect hold is derived per transport from the link options FreeSWITCH is started with.
Nothing types the number twice: the Lua scripts, the link dict in fsva.hold and the gap fill must agree."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from fsva.hold import (
    DEFAULT_HOLD_S,
    EARSHOT_HOLD_S,
    EARSHOT_LINK,
    HOLD_MARGIN_S,
    RETRY_WAIT_S,
    gap_fill_max_frames,
    hold_s,
    lua_link_options,
    start_line_options,
)
from fsva.session.session import SessionSettings
from fsva.transport.earshot import GAP_FILL_MAX_FRAMES
from fsva.worker.main import _settings
from fsva.worker.transports import EarshotTransport

SCRIPTS = Path(__file__).resolve().parents[2] / "freeswitch" / "scripts"
LUA = ("fsva_place.lua", "fsva_direct.lua")

PLACE = (
    'local START_OPTS = "proto=twilio dtmf=on vad=on commands=transfer,hangup "\n'
    '  .. "connect_timeout=2 liveness=5 ping=1 reconnect_deadline=3"\n\nlocal x = 1\n'
)
DIRECT = (
    'local r = api:executeString("earshot " .. uuid .. " start " .. url\n'
    '  .. " proto=twilio connect_timeout=2 liveness=5 ping=1 reconnect_deadline=3") or ""\n'
)


def _real(name: str) -> dict[str, float]:
    return lua_link_options(name, (SCRIPTS / name).read_text())


def test_the_earshot_hold_is_deadline_plus_connect_timeout_plus_retry_wait_plus_margin_7_5_s() -> None:
    assert (
        EARSHOT_HOLD_S
        == EARSHOT_LINK["reconnect_deadline"] + EARSHOT_LINK["connect_timeout"] + RETRY_WAIT_S + HOLD_MARGIN_S
    )
    assert EARSHOT_HOLD_S == 7.5


def test_the_hold_is_not_below_the_floor_deadline_plus_connect_timeout_plus_two() -> None:
    assert EARSHOT_HOLD_S >= EARSHOT_LINK["reconnect_deadline"] + EARSHOT_LINK["connect_timeout"] + 2 == 7


def test_ping_does_not_move_the_hold_because_it_has_no_bearing_on_reconnect_time() -> None:
    assert hold_s({**EARSHOT_LINK, "ping": 2.0}) == EARSHOT_HOLD_S
    assert lua_link_options("fsva_place.lua", PLACE.replace("ping=1", "ping=2")) == EARSHOT_LINK


def test_both_real_scripts_start_earshot_with_the_options_the_hold_was_derived_from() -> None:
    for name in LUA:
        assert _real(name) == EARSHOT_LINK, name


def test_the_two_real_scripts_agree_on_every_start_option_not_only_the_link_ones() -> None:
    assert start_line_options(
        "fsva_place.lua", (SCRIPTS / "fsva_place.lua").read_text()
    ) == start_line_options("fsva_direct.lua", (SCRIPTS / "fsva_direct.lua").read_text())


def test_the_start_command_in_place_lua_actually_uses_the_options_it_defines() -> None:
    text = (SCRIPTS / "fsva_place.lua").read_text()
    starts = [ln for ln in text.splitlines() if "executeString(" in ln and '" start "' in ln]
    assert len(starts) == 1 and "START_OPTS" in starts[0]  # the anchor is the assignment, not its use


def test_the_samples_parse_and_the_parser_reads_the_start_command_only() -> None:
    assert lua_link_options("fsva_place.lua", PLACE) == EARSHOT_LINK
    assert lua_link_options("fsva_direct.lua", DIRECT) == EARSHOT_LINK


@pytest.mark.parametrize("name,text", [("fsva_place.lua", PLACE), ("fsva_direct.lua", DIRECT)])
def test_a_comment_cannot_keep_an_option_the_start_line_lost(name: str, text: str) -> None:
    lost = text.replace("connect_timeout=2 ", "")
    with pytest.raises(ValueError, match="connect_timeout"):
        lua_link_options(name, lost + "\n-- connect_timeout=2 is how long one connect may take\n")
    with pytest.raises(ValueError, match="connect_timeout"):
        lua_link_options(name, lost + "\n--[[ connect_timeout=2 ]]\n")


@pytest.mark.parametrize("name,text", [("fsva_place.lua", PLACE), ("fsva_direct.lua", DIRECT)])
def test_a_comment_inside_the_start_statement_cannot_keep_an_option_either(name: str, text: str) -> None:
    lost = text.replace("connect_timeout=2 ", '" -- connect_timeout=2\n  .. "')
    assert "-- connect_timeout=2" in lost
    with pytest.raises(ValueError, match="connect_timeout"):
        lua_link_options(name, lost)


@pytest.mark.parametrize("name,text", [("fsva_place.lua", PLACE), ("fsva_direct.lua", DIRECT)])
def test_a_second_string_with_the_same_option_is_refused_even_with_the_same_value(
    name: str, text: str
) -> None:
    with pytest.raises(ValueError, match="reconnect_deadline"):
        lua_link_options(name, text + '\nlocal OLD = "reconnect_deadline=3"\n')


def test_an_option_in_the_start_line_is_found_in_any_order_and_a_missing_one_is_refused() -> None:
    shuffled = 'local START_OPTS = "reconnect_deadline=3 ping=1 connect_timeout=2"\n\n'
    assert lua_link_options("fsva_place.lua", shuffled) == EARSHOT_LINK
    with pytest.raises(ValueError, match="no start command"):
        lua_link_options("fsva_place.lua", 'local OTHER = "reconnect_deadline=3 connect_timeout=2"\n')


def test_the_gap_fill_limit_is_the_hold_times_fifty_frames_rounded_up() -> None:
    assert gap_fill_max_frames(7.5) == 375
    assert gap_fill_max_frames(7.51) == 376  # 50 frames a second, never fewer than the hold
    assert GAP_FILL_MAX_FRAMES == math.ceil(EARSHOT_HOLD_S * 50) == 375


def test_the_session_holds_for_the_transport_it_runs_on() -> None:
    assert EarshotTransport().hold_s == EARSHOT_HOLD_S
    assert SessionSettings().reconnect_hold_s == DEFAULT_HOLD_S == EARSHOT_HOLD_S


def test_the_worker_gives_each_session_the_hold_of_the_transport_it_runs_on() -> None:
    class Other(EarshotTransport):
        hold_s = 3.25

    assert _settings(Other(), False).reconnect_hold_s == 3.25
    assert _settings(EarshotTransport(), False).reconnect_hold_s == 7.5
