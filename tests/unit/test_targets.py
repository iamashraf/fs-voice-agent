"""FSVA_TRANSFER_TARGET and FSVA_FALLBACK_TARGET reach the dialplan, so they are one safe token."""

from __future__ import annotations

import pytest

from fsva.agents.definition import Agent, fallback_target, transfer_target
from fsva.worker.worker import WorkerConfig

VARS = [("FSVA_TRANSFER_TARGET", transfer_target), ("FSVA_FALLBACK_TARGET", fallback_target)]
BAD = ["", " ", "a b", "a;b", "a\nb", "ext_1\n", "caf\xe9", "a/b", "a$(id)"]


@pytest.mark.parametrize("bad", BAD, ids=repr)
@pytest.mark.parametrize(("var", "fn"), VARS)
def test_a_bad_target_stops_startup_naming_the_variable_not_the_value(
    var: str, fn: object, bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(var, bad)
    with pytest.raises(SystemExit) as e:
        fn()  # type: ignore[operator]
    msg = str(e.value)
    assert var in msg
    assert not bad.strip() or bad.strip() not in msg


@pytest.mark.parametrize(("var", "fn"), VARS)
def test_a_valid_target_is_used(var: str, fn: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(var, "ext_1000")
    assert fn() == "ext_1000"  # type: ignore[operator]


@pytest.mark.parametrize(("var", "fn"), VARS)
def test_a_target_is_capped_at_64_characters(var: str, fn: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(var, "a" * 64)
    assert fn() == "a" * 64  # type: ignore[operator]
    monkeypatch.setenv(var, "a" * 65)
    with pytest.raises(SystemExit) as e:
        fn()  # type: ignore[operator]
    assert var in str(e.value) and "a" * 65 not in str(e.value)


def test_the_defaults_are_valid() -> None:
    assert transfer_target() == "fsva_to_support" and fallback_target() == "fsva_to_fallback"


def test_the_worker_config_and_the_agent_take_the_fallback_through_the_same_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FSVA_FALLBACK_TARGET", "a;b")
    with pytest.raises(SystemExit, match="FSVA_FALLBACK_TARGET"):
        WorkerConfig()
    with pytest.raises(SystemExit, match="FSVA_FALLBACK_TARGET"):
        Agent("a", "i", "g")
