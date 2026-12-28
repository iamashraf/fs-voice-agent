"""FreeSWITCH config must not put secrets where FreeSWITCH logs them."""

from __future__ import annotations

import re
from pathlib import Path

FS = Path(__file__).resolve().parents[2] / "freeswitch"
XML = (FS / "conf" / "freeswitch.xml").read_text()


def test_dialplan_never_carries_the_worker_token() -> None:
    dialplan = XML[XML.index('<section name="dialplan"') :]
    # The dialplan executor logs each app with its expanded data at INFO.
    assert "EARSHOT_AUTH" not in dialplan
    assert "fsva_worker_token" not in dialplan
    assert "fsva_dispatcher_key" not in dialplan
    assert "esl_key" not in dialplan.replace(
        "fsva_esl_key.lua", ""
    )  # the key is set from Lua, not by a dialplan app


def test_direct_extension_runs_a_lua_script_that_sets_the_token_without_logging_it() -> None:
    assert 'data="fsva_direct.lua"' in XML
    lua = (FS / "scripts" / "fsva_direct.lua").read_text()
    assert 'setVariable("EARSHOT_AUTH"' in lua
    assert not re.search(r"consoleLog\([^)]*token", lua)


def test_esl_extension_falls_through_to_the_fallback_after_the_socket_closes() -> None:
    ext = XML.split('name="fsva_agent_esl"', 1)[1].split("</extension>", 1)[0]
    apps = re.findall(r'<action application="(\w+)" data="([^"]*)"', ext)
    assert "^5002$" in ext
    assert apps[-2:] == [
        ("socket", "$${fsva_esl_peer} full"),
        ("transfer", "fsva_to_fallback XML fsva_internal"),
    ]
    assert "async" not in apps[-2][1]  # async would run the transfer at once
    assert "fsva_agent=support" in ext


def test_console_does_not_log_debug_where_mod_curl_prints_the_dispatcher_key() -> None:
    console = re.search(r'<map name="all" value="([^"]*)"', XML)
    assert console is not None and "debug" not in console.group(1).split(",")
    assert '<param name="loglevel" value="info"/>' in XML


def test_esl_extension_sets_the_key_from_lua_right_before_the_socket_without_logging_it() -> None:
    ext = XML.split('name="fsva_agent_esl"', 1)[1].split("</extension>", 1)[0]
    apps = [a for a, _ in re.findall(r'<action application="(\w+)" data="([^"]*)"', ext)]
    assert ext.index('data="fsva_esl_key.lua"') < ext.index('application="socket"')
    assert apps[-3:] == ["lua", "socket", "transfer"]
    lua = (FS / "scripts" / "fsva_esl_key.lua").read_text()
    assert 'getGlobalVariable("fsva_esl_key")' in lua and 'setVariable("fsva_esl_key"' in lua
    assert not re.search(r"consoleLog", lua)
    assert 'data="fsva_esl_key=echo ${FSVA_ESL_KEY:-}"' in XML
