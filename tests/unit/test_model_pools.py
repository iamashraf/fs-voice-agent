"""STT and TTS run on separate thread pools, so a queued Whisper job never delays another call's speech."""

from __future__ import annotations

import threading

import pytest

from fsva.providers import local


async def test_stt_and_tts_run_on_their_own_pools() -> None:
    stt = await local._in_stt(lambda: threading.current_thread().name)
    tts = await local._in_tts(lambda: threading.current_thread().name)
    assert stt.startswith("fsva-stt")
    assert tts.startswith("fsva-tts")


def test_pool_size_reads_the_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FSVA_STT_THREADS", "3")
    assert local._pool_size("FSVA_STT_THREADS", 2) == 3
    monkeypatch.delenv("FSVA_STT_THREADS")
    assert local._pool_size("FSVA_STT_THREADS", 2) == 2


@pytest.mark.parametrize("bad", ["0", "-1", "two", ""])
def test_pool_size_rejects_bad_values_naming_the_variable(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("FSVA_TTS_THREADS", bad)
    with pytest.raises(ValueError, match="FSVA_TTS_THREADS"):
        local._pool_size("FSVA_TTS_THREADS", 2)
