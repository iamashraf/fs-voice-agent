"""tools/make_pause_wavs.py: the inserted pause is exact silence and the speech is untouched."""

import importlib.util
import wave
from pathlib import Path
from types import ModuleType

import numpy as np

_spec = importlib.util.spec_from_file_location(
    "make_pause_wavs", Path(__file__).resolve().parents[2] / "tools" / "make_pause_wavs.py"
)
assert _spec is not None and _spec.loader is not None
mod: ModuleType = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

RATE = 8000


def _read(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")


def _synthetic(p: Path) -> np.ndarray:
    t = np.arange(RATE) / RATE  # 1 s tone, 200 ms quiet at 0.4 s, 1 s tone
    tone = (3000 * np.sin(2 * np.pi * 300 * t)).astype("<i2")
    x = np.concatenate([tone[: RATE * 2 // 5], np.zeros(RATE // 5, "<i2"), tone, tone[:1000]])
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(x.tobytes())
    return x


def test_pause_grows_length_by_exactly_n_ms_and_keeps_samples(tmp_path: Path) -> None:
    x = _synthetic(tmp_path / "a.wav")
    mod.insert_pause(tmp_path / "a.wav", tmp_path / "out.wav", 500)
    y = _read(tmp_path / "out.wav")
    assert len(y) == len(x) + RATE * 500 // 1000
    at = mod.split_point(x, RATE)
    assert 0.4 * RATE <= at <= 0.6 * RATE  # centre of the quiet gap
    assert np.array_equal(y[:at], x[:at])
    assert not y[at : at + 4000].any()
    assert np.array_equal(y[at + 4000 :], x[at:])


def test_no_quiet_gap_splits_at_the_middle() -> None:
    tone = (3000 * np.sin(np.arange(RATE) * 0.2)).astype("<i2")
    assert mod.split_point(tone, RATE) == RATE // 2


def test_main_writes_three_files_per_name(tmp_path: Path) -> None:
    _synthetic(tmp_path / "q1.wav")
    mod.main([str(tmp_path), str(tmp_path / "o"), "q1"])
    assert sorted(p.name for p in (tmp_path / "o").iterdir()) == ["q1_p350.wav", "q1_p500.wav", "q1_p700.wav"]
