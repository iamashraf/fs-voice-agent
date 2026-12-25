"""PCM helpers: frames, padding, level, G.711 mu-law, resampling (numpy only)."""

from __future__ import annotations

import math

import numpy as np

FRAME_MS = 20


def frame_bytes(rate: int) -> int:
    return rate * FRAME_MS // 1000 * 2


def pcm_ms(nbytes: int, rate: int) -> int:
    return nbytes // 2 * 1000 // rate


def ms_bytes(ms: int, rate: int) -> int:
    return ms * rate // 1000 * 2


def pad_to_frame(pcm: bytes, rate: int) -> bytes:
    """mod_earshot never plays a remnant shorter than one frame, so pad every utterance end."""
    fb = frame_bytes(rate)
    rem = len(pcm) % fb
    return pcm if rem == 0 else pcm + b"\x00" * (fb - rem)


def rms_dbfs(pcm: bytes) -> float:
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if x.size == 0:
        return -120.0
    rms = math.sqrt(float(np.mean(x * x)))
    return 20 * math.log10(max(rms, 1e-6) / 32768.0)


_BIAS = 0x84
_CLIP = 32635


def _build_decode_table() -> np.ndarray:
    u = ~np.arange(256, dtype=np.int32) & 0xFF
    sign = u & 0x80
    exponent = (u >> 4) & 0x07
    mantissa = u & 0x0F
    mag = (((mantissa << 3) + _BIAS) << exponent) - _BIAS
    table: np.ndarray = np.where(sign != 0, -mag, mag).astype("<i2")
    return table


_DECODE = _build_decode_table()


def mulaw_decode(data: bytes) -> bytes:
    return bytes(_DECODE[np.frombuffer(data, dtype=np.uint8)].tobytes())


def mulaw_encode(pcm: bytes) -> bytes:
    x = np.frombuffer(pcm, dtype="<i2").astype(np.int32)
    sign = np.where(x < 0, 0x80, 0)
    mag = np.minimum(np.abs(x), _CLIP) + _BIAS
    exponent = np.floor(np.log2(mag)).astype(np.int32) - 7
    exponent = np.clip(exponent, 0, 7)
    mantissa = (mag >> (exponent + 3)) & 0x0F
    return bytes((~(sign | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8).tobytes())


def _lowpass(x: np.ndarray, cutoff: float, taps: int = 101) -> np.ndarray:
    """Windowed-sinc FIR; cutoff in cycles per sample (0..0.5)."""
    n = np.arange(taps) - (taps - 1) / 2
    h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
    h /= h.sum()
    return np.convolve(x, h, mode="same")


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Low-pass below the target Nyquist when downsampling, then interpolate.

    shortcut: each call is filtered on its own, so chunk edges get a few samples of
    filter ramp; fine for whole TTS sentences, upgrade to a stateful polyphase filter
    if a provider streams tiny chunks.
    """
    if src == dst or not pcm:
        return pcm
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if dst < src:
        x = _lowpass(x, 0.45 * dst / src)
    n_out = int(len(x) * dst / src)
    y = np.interp(np.arange(n_out) * (src / dst), np.arange(len(x)), x)
    return bytes(np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes())
