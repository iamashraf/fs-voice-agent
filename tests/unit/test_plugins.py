"""FSVA_PLUGINS: strict module names, no exception text in the error."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from fsva.registry import load_plugins

BAD = {
    "slash": "a/b",
    "path": "../evil",
    "leading_dot": ".mod",
    "trailing_dot": "mod.",
    "double_dot": "a..b",
    "empty_entry": "good,,other",
    "trailing_comma": "good,",
    "space_inside": "a b",
    "shell": "a;rm -rf x",
    "backtick": "a`id`",
    "dollar": "a$(id)",
    "unicode": "m\xf6d",
    "newline": "a\nb",
}


@pytest.mark.parametrize("value", BAD.values(), ids=BAD.keys())
def test_a_bad_plugin_entry_is_refused_naming_the_variable_and_index_not_the_value(value: str) -> None:
    with pytest.raises(SystemExit) as e:
        load_plugins({"FSVA_PLUGINS": value})
    msg = str(e.value)
    assert "FSVA_PLUGINS" in msg and "entry" in msg
    assert value not in msg and value.strip() not in msg


def test_the_index_of_the_bad_entry_is_named() -> None:
    with pytest.raises(SystemExit, match=r"FSVA_PLUGINS: entry 1 "):
        load_plugins({"FSVA_PLUGINS": "os,a/b"})


def test_plugins_are_off_unless_the_variable_is_set() -> None:
    load_plugins({})
    load_plugins({"FSVA_PLUGINS": ""})


def test_an_import_failure_names_the_type_and_plugin_but_not_the_exception_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "canary_plugin_mod.py").write_text("raise RuntimeError('CANARY-7f3a')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        with pytest.raises(SystemExit) as e:
            load_plugins({"FSVA_PLUGINS": "canary_plugin_mod"})
    finally:
        sys.modules.pop("canary_plugin_mod", None)
    msg = str(e.value)
    assert "RuntimeError" in msg and "canary_plugin_mod" in msg
    assert "CANARY-7f3a" not in msg and "CANARY-7f3a" not in caplog.text
    assert e.value.__cause__ is None and e.value.__suppress_context__


@pytest.mark.parametrize("exc", ["SystemExit('CANARY-5d2e')", "ValueError('CANARY-5d2e')"])
def test_a_plugin_that_raises_even_systemexit_is_reported_by_type_only(
    exc: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "canary_exit_mod.py").write_text(f"raise {exc}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        with pytest.raises(SystemExit) as e:
            load_plugins({"FSVA_PLUGINS": "canary_exit_mod"})
    finally:
        sys.modules.pop("canary_exit_mod", None)
    msg = str(e.value)
    assert "canary_exit_mod" in msg and exc.split("(")[0] in msg
    out = capfd.readouterr()
    assert "CANARY-5d2e" not in msg + out.out + out.err + caplog.text


def test_a_plugin_keyboard_interrupt_is_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "canary_kbd_mod.py").write_text("raise KeyboardInterrupt\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        with pytest.raises(KeyboardInterrupt):
            load_plugins({"FSVA_PLUGINS": "canary_kbd_mod"})
    finally:
        sys.modules.pop("canary_kbd_mod", None)


def test_a_plugin_name_is_capped_at_64_characters() -> None:
    ok, too_long = "a" * 64, "a" * 65
    with pytest.raises(SystemExit, match="cannot import"):
        load_plugins({"FSVA_PLUGINS": ok})  # valid name, so it gets as far as the import
    with pytest.raises(SystemExit, match=r"FSVA_PLUGINS: entry 0 ") as e2:
        load_plugins({"FSVA_PLUGINS": too_long})
    assert too_long not in str(e2.value)
