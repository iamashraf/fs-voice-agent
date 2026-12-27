"""local_providers: what the startup log says, the warm-up, and the Kokoro to say fallback. No model files."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from fsva.clock import FakeClock
from fsva.providers.fakes import FakeLlm, FakeStt, FakeTts
from fsva.providers.local import SayTts
from fsva.registry import Registry
from fsva.worker import factory


def _isolated(monkeypatch: pytest.MonkeyPatch, *registries: Registry[Any]) -> None:
    for reg in registries:
        monkeypatch.setattr(reg, "_items", dict(reg._items))


WARMED: list[str] = []


class WarmStt(FakeStt):
    def warm(self) -> None:
        WARMED.append("stt")


class WarmTts(FakeTts):
    def warm(self) -> None:
        WARMED.append("tts")


def _toys(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    _isolated(monkeypatch, factory.STT, factory.LLM, factory.TTS)
    WARMED.clear()
    factory.STT.register("toy", lambda env: lambda: WarmStt({}))
    factory.LLM.register("toy", lambda env: lambda: FakeLlm(FakeClock(), []))
    factory.TTS.register("toy", lambda env: WarmTts)
    return {"FSVA_STT": "toy", "FSVA_LLM": "toy", "FSVA_TTS": "toy", "FSVA_VAD": "energy"}


def test_the_selected_models_are_warmed_before_the_worker_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    factory.local_providers(_toys(monkeypatch))
    assert sorted(WARMED) == ["stt", "tts"]


def test_the_startup_log_names_what_runs_not_what_was_asked_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = _toys(monkeypatch)
    env.update({"FSVA_TTS": "kokoro", "FSVA_KOKORO_MODEL": str(tmp_path / "no.onnx")})
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/say")
    with caplog.at_level(logging.INFO, logger="fsva.worker"):
        factory.local_providers(env)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("providers "))
    assert "tts=SayTts" in line and "kokoro" not in line.lower()
    assert "stt=WarmStt" in line


def test_missing_kokoro_files_fall_back_to_say_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/say")
    env = {"FSVA_KOKORO_MODEL": str(tmp_path / "m.onnx"), "FSVA_KOKORO_VOICES": str(tmp_path / "v.bin")}
    with caplog.at_level(logging.WARNING, logger="fsva.worker"):
        assert factory._kokoro(env) is SayTts
    assert "FALLBACK" in caplog.text


def test_missing_kokoro_files_and_no_say_stop_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="no TTS"):
        factory._kokoro({})
