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


def test_direct_extension_runs_a_lua_script_that_sets_the_token_without_logging_it() -> None:
    assert 'data="fsva_direct.lua"' in XML
    lua = (FS / "scripts" / "fsva_direct.lua").read_text()
    assert 'setVariable("EARSHOT_AUTH"' in lua
    assert not re.search(r"consoleLog\([^)]*token", lua)


def test_console_does_not_log_debug_where_mod_curl_prints_the_dispatcher_key() -> None:
    console = re.search(r'<map name="all" value="([^"]*)"', XML)
    assert console is not None and "debug" not in console.group(1).split(",")
    assert '<param name="loglevel" value="info"/>' in XML
