"""Phase 0 check: how fast are the local STT, LLM, TTS and VAD on this machine?

uv run --extra local python scripts/bench_providers.py
Env: FSVA_KOKORO_MODEL, FSVA_KOKORO_VOICES, FSVA_OLLAMA_MODEL (default llama3.2), FSVA_WHISPER_MODEL.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import time
import wave

from fsva.audio import pcm_ms
from fsva.providers.local import KokoroTts, OllamaLlm, SayTts, WhisperStt
from fsva.turn.vad import SileroVad

QUESTION = "Hi, what time do you open on Saturday?"


def say_pcm(text: str) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "q.wav")
        subprocess.run(["say", "-o", path, "--data-format=LEI16@8000", text], check=True)
        with wave.open(path) as w:
            return w.readframes(w.getnframes())


async def main() -> None:
    out: dict[str, object] = {}
    pcm = say_pcm(QUESTION)
    stt = WhisperStt(os.environ.get("FSVA_WHISPER_MODEL", "base.en"))
    await stt.push(pcm)
    await stt.transcribe()  # warm up
    t = time.perf_counter()
    text = await stt.transcribe()
    out["stt"] = {
        "model": os.environ.get("FSVA_WHISPER_MODEL", "base.en"),
        "audio_ms": pcm_ms(len(pcm), 8000),
        "ms": round((time.perf_counter() - t) * 1000),
        "text": text,
    }

    vad = SileroVad("models/silero_vad.onnx")
    t = time.perf_counter()
    probs: list[float] = []
    for i in range(0, len(pcm) - 319, 320):
        probs += await vad.process(pcm[i : i + 320])
    out["vad"] = {
        "windows": len(probs),
        "ms_per_window": round((time.perf_counter() - t) * 1000 / len(probs), 3),
    }

    for model in (os.environ.get("FSVA_OLLAMA_MODEL", "llama3.2"), "qwen2.5:1.5b"):
        llm = OllamaLlm(model)
        msgs = [
            {"role": "system", "content": "Answer in one short sentence."},
            {"role": "user", "content": text},
        ]
        async for _ in llm.reply(msgs, []):  # warm up / load
            pass
        t = time.perf_counter()
        first, words = None, ""
        async for ev in llm.reply(msgs, []):
            first = first or time.perf_counter()
            words += getattr(ev, "text", "")
        out[f"llm:{model}"] = {
            "first_token_ms": round(((first or t) - t) * 1000),
            "total_ms": round((time.perf_counter() - t) * 1000),
            "text": words.strip(),
        }

    sentence = "We open at nine on Saturday morning."
    ttss: list[tuple[str, object]] = [("say_fallback", SayTts())]
    if os.environ.get("FSVA_KOKORO_MODEL"):
        ttss.insert(
            0, ("kokoro", KokoroTts(os.environ["FSVA_KOKORO_MODEL"], os.environ["FSVA_KOKORO_VOICES"]))
        )
    for name, tts in ttss:
        async for _ in tts.speak("Warm up."):  # type: ignore[attr-defined]
            pass
        t = time.perf_counter()
        audio = b"".join([c async for c in tts.speak(sentence)])  # type: ignore[attr-defined]
        out[f"tts:{name}"] = {
            "ms": round((time.perf_counter() - t) * 1000),
            "audio_ms": pcm_ms(len(audio), tts.sample_rate),
        }  # type: ignore[attr-defined]
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
