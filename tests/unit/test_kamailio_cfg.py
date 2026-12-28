"""The Kamailio test front must start, not just parse.

`kamailio -c` says "config file ok" for a transformation whose module is not loaded. The failure only shows
when the process starts and fixes up the script, so these checks read the file instead.
"""

import re
from pathlib import Path

CFG = (Path(__file__).resolve().parents[2] / "kamailio" / "kamailio.cfg").read_text()
SCRIPT = "\n".join(ln for ln in CFG.splitlines() if not ln.lstrip().startswith("#"))
LOADED = set(re.findall(r'^loadmodule "([^"]+)"', SCRIPT, re.M))

# Transformation classes that the Kamailio core provides. Any other class comes from a module.
CORE_CLASSES = {"s", "uri", "via", "param", "nameaddr", "csv", "tobody", "line", "urialias"}
MODULE_FOR_CLASS = {"re": "textops.so"}


def test_every_transformation_class_in_the_script_has_its_module_loaded() -> None:
    used = set(re.findall(r"\{(\w+)\.\w+", SCRIPT))
    assert used, "the pattern finds no transformation: fix this test, do not delete it"
    unknown = used - CORE_CLASSES - MODULE_FOR_CLASS.keys()
    assert not unknown, f"add {sorted(unknown)} to CORE_CLASSES or MODULE_FOR_CLASS"
    missing = {
        c: MODULE_FOR_CLASS[c] for c in used & MODULE_FOR_CLASS.keys() if MODULE_FOR_CLASS[c] not in LOADED
    }
    assert not missing, f"transformation class without its module (Kamailio exits at start): {missing}"


def test_the_call_id_sanitizer_also_replaces_line_breaks() -> None:
    # Without the s flag [^...] does not match a line break, so a folded Call-ID would still split the log line.
    flags = re.findall(r"\{re\.subst,/[^/]*/[^/]*/(\w*)\}", SCRIPT)
    assert flags, "no re.subst in the script: fix this test, do not delete it"
    assert all("s" in f and "g" in f for f in flags), flags
