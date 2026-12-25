"""Voice activity detection on 32 ms windows (256 samples at 8 kHz)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Protocol

import numpy as np

WINDOW_SAMPLES = 256  # 32 ms at 8 kHz, what Silero takes at this rate
CONTEXT_SAMPLES = 32  # Silero v5 OnnxWrapper prepends the last 32 samples at 8 kHz


class Vad(Protocol):
    window_ms: int

    async def process(self, pcm: bytes) -> list[float]:
        """Speech probability for every window completed by this frame."""
        ...

    def reset(self) -> None: ...


class _Windower:
    def __init__(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)

    def push(self, pcm: bytes) -> list[np.ndarray]:
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        self._buf = np.concatenate([self._buf, x])
        out = []
        while self._buf.size >= WINDOW_SAMPLES:
            out.append(self._buf[:WINDOW_SAMPLES])
            self._buf = self._buf[WINDOW_SAMPLES:]
        return out

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)


class EnergyVad:
    """FALLBACK, not Silero: RMS threshold. Used in unit tests and when no model file exists."""

    window_ms = 32

    def __init__(self, threshold: float = 0.01):
        self._threshold = threshold
        self._win = _Windower()

    async def process(self, pcm: bytes) -> list[float]:
        return [1.0 if float(np.sqrt(np.mean(w * w))) > self._threshold else 0.0 for w in self._win.push(pcm)]

    def reset(self) -> None:
        self._win.reset()


class SileroVad:
    """Silero VAD v5 ONNX at 8 kHz. Keeps model state and 32-sample context between windows."""

    window_ms = 32

    def __init__(self, model_path: Path | str):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._sess: Any = ort.InferenceSession(
            str(model_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._win = _Windower()
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)
        self._win.reset()

    def infer(self, window: np.ndarray) -> float:
        x = np.concatenate([self._context, window]).reshape(1, -1).astype(np.float32)
        out, self._state = self._sess.run(
            None, {"input": x, "state": self._state, "sr": np.array(8000, dtype=np.int64)}
        )
        self._context = x[0, -CONTEXT_SAMPLES:]
        return float(out[0][0])

    async def process(self, pcm: bytes) -> list[float]:
        loop = asyncio.get_running_loop()
        return [await loop.run_in_executor(None, self.infer, w) for w in self._win.push(pcm)]
