"""tools/verify_live.py: the compose profiles are forced to fake plus kamailio, whatever .env says."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "verify_live", Path(__file__).resolve().parents[2] / "tools" / "verify_live.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # @dataclass looks its module up here
    with patch("shutil.which", return_value="/bin/true"):  # no podman or docker needed to import
        spec.loader.exec_module(mod)
    return mod


def test_verify_live_forces_the_fake_and_kamailio_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROFILES", "real")
    assert _load().ENV["COMPOSE_PROFILES"] == "fake,kamailio"


BOTH = {
    "answered call, greeting, conversation, barge-in",
    "via Kamailio",
    "worker stopped",
    "worker killed mid-call",
    "no capacity (busy)",
    "dispatcher stopped",
}
ESL_ONLY = {"ESL port unreachable", "wrong key rejected", "missing key rejected"}


def test_every_real_call_scenario_runs_on_both_extensions_except_the_listed_esl_ones() -> None:
    mod = _load()
    table = {s.name: s.exts for s in mod.SCENARIOS}
    assert {n for n, e in table.items() if e == (mod.LUA_EXT, mod.ESL_EXT)} == BOTH
    assert {n for n, e in table.items() if e == (mod.ESL_EXT,)} == ESL_ONLY
    assert (
        set(table) == BOTH | ESL_ONLY
    )  # nothing runs on 5000 alone: direct mode is ext 5001, see NOT_COVERED


def test_the_runner_has_one_function_per_scenario_and_says_what_it_does_not_cover() -> None:
    mod = _load()
    assert all(callable(s.run) for s in mod.SCENARIOS)
    assert "5001" in mod.NOT_COVERED
