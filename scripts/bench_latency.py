"""Offline latency bench: Whisper threads and Kokoro create vs create_stream. No Ollama, no network.

HF_HUB_OFFLINE=1 uv run --extra local python scripts/bench_latency.py [wav ...]
Env: FSVA_KOKORO_MODEL, FSVA_KOKORO_VOICES (default models/), FSVA_RUNS (default 5).
"""

from __future__ import annotations

import asyncio
import glob
import os
import statistics
import time
import wave

import numpy as np
from faster_whisper import WhisperModel
from kokoro_onnx import Kokoro

from fsva.audio import resample

RUNS = int(os.environ.get("FSVA_RUNS", "5"))
REPLIES = (
    "We open at 9 a.m. on Saturday.",
    "I do not have that information. Would you like me to transfer you to a person who can assist you?",
)


def load_wav16k(path: str) -> np.ndarray:
    with wave.open(path) as w:
        pcm = resample(w.readframes(w.getnframes()), w.getframerate(), 16000)
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def timed(fn, runs: int = RUNS) -> tuple[float, list[float]]:  # type: ignore[no-untyped-def]
    t = time.perf_counter()
    fn()
    cold = (time.perf_counter() - t) * 1000
    warm = []
    for _ in range(runs):
        t = time.perf_counter()
        fn()
        warm.append((time.perf_counter() - t) * 1000)
    return cold, warm


def row(name: str, cold: float, warm: list[float], extra: str = "") -> None:
    print(
        f"{name:42s} cold {cold:7.0f}  warm median {statistics.median(warm):6.0f}  min {min(warm):6.0f} {extra}"
    )


def whisper_rows(wavs: list[str]) -> None:
    for model in ("base.en", "tiny.en"):
        for threads in (0, 4, 8):
            try:
                m = WhisperModel(
                    model, device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=True
                )
            except Exception as e:  # model not present locally
                print(f"{model}: skipped ({type(e).__name__})")
                break
            for p in wavs:
                audio = load_wav16k(p)

                def run(m=m, audio=audio) -> str:  # type: ignore[no-untyped-def]
                    segs, _ = m.transcribe(
                        audio,
                        language="en",
                        beam_size=1,
                        condition_on_previous_text=False,
                        without_timestamps=True,
                    )
                    return " ".join(s.text.strip() for s in segs)

                cold, warm = timed(run)
                row(
                    f"stt {model} threads={threads or 'default'} {os.path.basename(p)} {len(audio) / 16000:.1f}s",
                    cold,
                    warm,
                    run(),
                )


async def first_chunk(k: Kokoro, text: str) -> tuple[float, float, int]:
    t = time.perf_counter()
    first = total = 0.0
    n = 0
    async for _ in k.create_stream(text, voice="af_heart", lang="en-us"):
        n += 1
        first = first or (time.perf_counter() - t) * 1000
    total = (time.perf_counter() - t) * 1000
    return first, total, n


def kokoro_rows() -> None:
    k = Kokoro(
        os.environ.get("FSVA_KOKORO_MODEL", "models/kokoro-v1.0.onnx"),
        os.environ.get("FSVA_KOKORO_VOICES", "models/voices-v1.0.bin"),
    )
    for text in REPLIES:
        cold, warm = timed(lambda t=text: k.create(t, voice="af_heart", lang="en-us"))
        row(f"tts create  {text[:28]!r}", cold, warm)
        runs = [asyncio.run(first_chunk(k, text)) for _ in range(RUNS + 1)]
        firsts = [r[0] for r in runs[1:]]
        row(
            f"tts stream first chunk {text[:20]!r}",
            runs[0][0],
            firsts,
            f"chunks={runs[0][2]} total={statistics.median(r[1] for r in runs[1:]):.0f}",
        )


if __name__ == "__main__":
    import sys

    files = sys.argv[1:] or sorted(glob.glob("demo/raw2/say/*.wav"))[:3]
    whisper_rows(files)
    kokoro_rows()
