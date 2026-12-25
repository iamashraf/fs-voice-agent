"""The pure parts of tools/sip_call.py: audible stretches by arrival time, tone detection."""

import importlib.util
import wave
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

_spec = importlib.util.spec_from_file_location(
    "sip_call", Path(__file__).resolve().parents[2] / "tools" / "sip_call.py"
)
assert _spec is not None and _spec.loader is not None
sip_call: ModuleType = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sip_call)


def test_runs_joins_short_gaps_and_splits_long_ones_by_arrival_time() -> None:
    loud, quiet = 2000.0, 0.0
    pkts = [(0.00, loud), (0.02, loud), (0.04, quiet), (0.20, loud), (1.00, loud), (1.02, loud)]
    assert sip_call.runs(pkts) == [(0.00, 0.22), (1.00, 1.04)]


def test_wav_round_trip_and_rate_check(tmp_path: Path) -> None:
    pcm = (1000 * np.sin(np.arange(800))).astype("<i2").tobytes()
    sip_call.save_wav(str(tmp_path / "a.wav"), pcm)
    assert sip_call.load_wav(str(tmp_path / "a.wav")) == pcm
    with wave.open(str(tmp_path / "b.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm)
    with pytest.raises(SystemExit):
        sip_call.load_wav(str(tmp_path / "b.wav"))


def test_has_freq_tells_the_fallback_tone_from_the_greeting() -> None:
    t = np.arange(8000) / 8000
    greeting = (3000 * np.sin(2 * np.pi * 440 * t)).astype("<i2").tobytes()
    fallback = (1500 * (np.sin(2 * np.pi * 480 * t) + np.sin(2 * np.pi * 620 * t))).astype("<i2").tobytes()
    assert sip_call.has_freq(fallback, 620.0) and not sip_call.has_freq(greeting, 620.0)
