import math

import numpy as np

from fsva.audio import mulaw_decode, mulaw_encode, pad_to_frame, resample


def _tone(freq: float, rate: int, ms: int = 200, amp: float = 8000) -> bytes:
    t = np.arange(rate * ms // 1000) / rate
    return (amp * np.sin(2 * math.pi * freq * t)).astype("<i2").tobytes()


def _rms(pcm: bytes) -> float:
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)[200:-200]
    return float(np.sqrt(np.mean(x * x)))


def test_mulaw_round_trip_is_close() -> None:
    pcm = _tone(440, 8000)
    back = np.frombuffer(mulaw_decode(mulaw_encode(pcm)), dtype="<i2").astype(int)
    orig = np.frombuffer(pcm, dtype="<i2").astype(int)
    assert np.max(np.abs(back - orig)) <= max(64, int(0.04 * 8000))
    assert mulaw_encode(b"\x00\x00") == b"\xff"  # G.711: silence encodes as 0xFF


def test_resample_24k_to_8k_keeps_speech_band_and_removes_alias() -> None:
    kept = resample(_tone(1000, 24000), 24000, 8000)
    aliased = resample(_tone(6000, 24000), 24000, 8000)  # would fold to 2 kHz without the filter
    assert len(kept) == 2 * 8000 * 200 // 1000
    assert _rms(kept) > 0.9 * 8000 / math.sqrt(2)
    assert _rms(aliased) < 0.03 * 8000 / math.sqrt(2)


def test_pad_to_whole_frame() -> None:
    assert len(pad_to_frame(b"\x01" * 330, 8000)) == 640
    assert len(pad_to_frame(b"\x01" * 320, 8000)) == 320
