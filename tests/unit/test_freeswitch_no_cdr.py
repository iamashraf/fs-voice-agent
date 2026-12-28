"""No call-detail-record module is loaded, so channel variables and dialplan data never reach a CDR.

Keys travel in channel variables and on one mod_curl command line (see SECURITY.md). A CDR writer
(mod_cdr_csv, mod_xml_cdr, mod_json_cdr, mod_odbc_cdr, mod_cdr_sqlite, mod_cdr_pg_csv) would copy
variables into files or a remote service that the leak scan does not read. Loading one needs a leak
scan of its output first.

Rule: loading any CDR writer needs its output in the leak scan first.
"""

from __future__ import annotations

import re
from pathlib import Path

CONF = Path(__file__).resolve().parents[2] / "freeswitch" / "conf"
LOAD = re.compile(r"<load\s+module=\"([^\"]+)\"")


def _loaded(text: str) -> list[str]:
    return LOAD.findall(re.sub(r"<!--.*?-->", "", text, flags=re.S))


def test_the_loader_finds_modules_and_ignores_comments() -> None:
    text = '<!-- <load module="mod_cdr_csv"/> --><load module="mod_sofia"/>'
    assert _loaded(text) == ["mod_sofia"]


def test_no_cdr_module_is_loaded_in_any_config() -> None:
    files = sorted(CONF.rglob("*.xml"))
    assert files, "no FreeSWITCH config found"
    loaded = [m for f in files for m in _loaded(f.read_text())]
    assert "mod_sofia" in loaded  # the scan really read the module list
    assert [m for m in loaded if "cdr" in m.lower()] == []
