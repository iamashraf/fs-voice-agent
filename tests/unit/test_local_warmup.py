"""Warm-up and thread settings of the local providers, with fake models (no model files)."""

import logging
from typing import Any

import numpy as np
import pytest

from fsva.providers import local


class FakeWhisper:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def transcribe(self, audio: np.ndarray, **_: Any) -> tuple[list[Any], None]:
        self.calls.append(audio.size)
        return [], None


class FakeKokoro:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def create(self, text: str, **_: Any) -> tuple[np.ndarray, int]:
        self.texts.append(text)
        return np.zeros(240, dtype=np.float32), 24000


def test_whisper_gets_the_cpu_thread_count(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []

    def make(*a: Any) -> FakeWhisper:
        seen.append(a)
        return FakeWhisper()

    monkeypatch.setattr(local, "_whisper", make)
    local.WhisperStt("base.en", cpu_threads=6)
    assert seen[0][-1] == 6
    local.WhisperStt("base.en")
    assert seen[1][-1] == 4


def test_whisper_warm_runs_one_dummy_transcription(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeWhisper()
    monkeypatch.setattr(local, "_whisper", lambda *a: fake)
    local.WhisperStt().warm()
    assert fake.calls == [16000]


def test_kokoro_warm_synthesises_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeKokoro()
    monkeypatch.setattr(local, "_kokoro", lambda *a: fake)
    local.KokoroTts("m", "v").warm()
    assert len(fake.texts) == 1


def test_warm_up_failure_is_logged_and_does_not_stop_startup(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        def warm(self) -> None:
            raise RuntimeError("no model")

    class Fine:
        done = False

        def warm(self) -> None:
            self.done = True

    fine = Fine()
    with caplog.at_level(logging.WARNING):
        local.warm_up(Broken(), fine)
    assert fine.done
    assert "warm-up failed" in caplog.text
