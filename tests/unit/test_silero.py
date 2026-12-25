"""Silero VAD v5 at 8 kHz against a loop copied from silero-vad v5.1.2 utils_vad.OnnxWrapper.

The speech sample and the reference probabilities are committed (tests/fixtures), so no TTS tool is
needed. The only requirement is the model file: the tests skip, with that reason, when
models/silero_vad.onnx is absent. Fetch it with scripts/fetch_models.sh.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from fsva.turn.vad import SileroVad

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "models" / "silero_vad.onnx"
FIX = ROOT / "tests" / "fixtures"
pytestmark = pytest.mark.skipif(
    not MODEL.exists(), reason="Silero model not fetched: run scripts/fetch_models.sh"
)


def _reference(audio: np.ndarray) -> list[float]:
    """OnnxWrapper.__call__ at 8 kHz: 256-sample windows, 32 samples of context, state carried."""
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.inter_op_num_threads = opts.intra_op_num_threads = 1
    sess = ort.InferenceSession(str(MODEL), sess_options=opts, providers=["CPUExecutionProvider"])
    state = np.zeros((2, 1, 128), dtype=np.float32)
    context = np.zeros((1, 32), dtype=np.float32)
    out: list[float] = []
    for i in range(0, len(audio) - 255, 256):
        x = np.concatenate([context, audio[i : i + 256].reshape(1, -1)], axis=1).astype(np.float32)
        prob, state = sess.run(None, {"input": x, "state": state, "sr": np.array(8000, dtype="int64")})
        context = x[..., -32:]
        out.append(float(prob[0][0]))
    return out


async def _ours(pcm: bytes) -> list[float]:
    vad = SileroVad(MODEL)
    probs: list[float] = []
    for i in range(0, len(pcm) - 319, 320):  # the session feeds 20 ms frames
        probs += await vad.process(pcm[i : i + 320])
    return probs


async def test_matches_reference_loop_and_separates_speech_from_silence() -> None:
    pcm = (FIX / "speech_8k.raw").read_bytes()  # leading silence, speech, trailing silence
    ours = await _ours(pcm)
    ref = _reference(np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0)
    assert len(ours) == len(ref)
    assert np.allclose(ours, ref, atol=1e-5)
    assert max(ours[:10]) < 0.5  # leading silence
    assert max(ours) > 0.8  # speech
    assert max(ours[-10:]) < 0.5  # trailing silence
    assert sum(p > 0.5 for p in ours) > 20 and sum(p < 0.3 for p in ours) > 20  # speech and silence frames


async def test_matches_the_probabilities_of_the_official_wrapper_from_the_fixture() -> None:
    """silero_ref.json comes from the official silero-vad package (tools/gen_silero_reference.py)."""
    ref = json.loads((FIX / "silero_ref.json").read_text())["probs"]
    ours = await _ours((FIX / "speech_8k.raw").read_bytes())
    assert len(ours) == len(ref)
    assert np.max(np.abs(np.array(ours) - np.array(ref))) < 1e-3
