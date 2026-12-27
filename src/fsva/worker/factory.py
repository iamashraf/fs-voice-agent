"""Build one Session per call from provider factories. The only place that wires real or fake models."""

from __future__ import annotations

import logging
import math
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fsva.agents.definition import Agent
from fsva.clock import Clock, RealClock
from fsva.providers.base import LanguageModel, SpeechToText, TextToSpeech
from fsva.providers.deadline import DeadlineStt, DeadlineTts
from fsva.providers.fakes import FakeLlm, FakeStt, FakeTts, RuleLlm, ScriptedStt
from fsva.replies.base import ReplyEngine
from fsva.replies.plain import PlainReplyEngine
from fsva.session.session import Session, SessionSettings
from fsva.transport.base import CallAudio, CallControl
from fsva.turn.endpoint import RuleEndOfTurn, TurnSettings
from fsva.turn.vad import EnergyVad, Vad


@dataclass
class Providers:
    stt: Callable[[], SpeechToText]
    llm: Callable[[], LanguageModel]
    tts: Callable[[], TextToSpeech]
    vad: Callable[[], Vad]


def fake_providers(clock: Clock, reply: str = "Thanks for calling.") -> Providers:
    return Providers(
        stt=lambda: FakeStt({}),
        llm=lambda: FakeLlm(clock, [reply] * 50),
        tts=lambda: FakeTts(),
        vad=lambda: EnergyVad(),
    )


def scripted_providers(clock: Clock) -> Providers:
    """Fake mode (--providers fake): real session, VAD, turn and transport code; scripted STT, LLM, tone TTS."""
    return Providers(
        stt=ScriptedStt,
        llm=lambda: RuleLlm(clock),
        tts=lambda: FakeTts(),
        vad=lambda: EnergyVad(),
    )


def make_engine(
    agent: Agent, llm: LanguageModel, clock: Clock, call_id: str, logger: logging.Logger | None = None
) -> ReplyEngine:
    if agent.engine == "plain":
        return PlainReplyEngine(llm, agent, clock=clock, call_id=call_id, logger=logger)
    from fsva.replies.langgraph_engine import LangGraphReplyEngine  # optional extra

    return LangGraphReplyEngine(agent.engine, llm, agent, clock=clock, call_id=call_id)


def build_session(  # noqa: PLR0913  composition root: it wires every collaborator
    agent: Agent,
    audio: CallAudio,
    control: CallControl,
    providers: Providers,
    clock: Clock,
    settings: SessionSettings | None = None,
    logger: logging.Logger | None = None,
    turn: TurnSettings | None = None,
) -> Session:
    return Session(
        agent=agent,
        audio=audio,
        control=control,
        stt=providers.stt(),
        tts=providers.tts(),
        engine=make_engine(agent, providers.llm(), clock, audio.info.call_id, logger),
        vad=providers.vad(),
        eot=RuleEndOfTurn(),
        clock=clock,
        settings=settings,
        turn=turn,
        logger=logger,
    )


def _limit(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, str(default))
    try:
        v = float(raw)
    except ValueError:
        v = 0.0
    if not math.isfinite(v) or v <= 0:
        raise SystemExit(f"{name} must be a number above 0, got {raw!r}")
    return v


def with_deadlines(p: Providers, clock: Clock, env: Mapping[str, str]) -> Providers:
    """Wrap STT and TTS so a hung model call ends in an error the session handles, not in silence."""
    stt_s = _limit(env, "FSVA_STT_TIMEOUT_S", 8.0)
    tts_s = _limit(env, "FSVA_TTS_TIMEOUT_S", 8.0)
    stt, tts = p.stt, p.tts
    return Providers(
        stt=lambda: DeadlineStt(stt(), clock, stt_s),
        llm=p.llm,
        tts=lambda: DeadlineTts(tts(), clock, tts_s),
        vad=p.vad,
    )


def local_providers(env: dict[str, str]) -> Providers:
    """Local default: no keys. FSVA_STT/LLM/TTS/VAD pick each piece; fallbacks are labelled in logs."""
    from fsva.providers.local import KokoroTts, OllamaLlm, SayTts, WhisperStt, warm_up
    from fsva.turn.vad import SileroVad

    stt_model = env.get("FSVA_WHISPER_MODEL", "base.en")
    threads = int(env.get("FSVA_WHISPER_THREADS", "4"))
    llm_model = env.get("FSVA_OLLAMA_MODEL", "llama3.2")
    ollama = env.get("FSVA_OLLAMA_URL", "http://localhost:11434")
    kokoro = env.get("FSVA_KOKORO_MODEL", "")
    voices = env.get("FSVA_KOKORO_VOICES", "")
    silero = env.get("FSVA_SILERO_MODEL", "models/silero_vad.onnx")
    use_kokoro = (
        env.get("FSVA_TTS", "kokoro") == "kokoro" and os.path.exists(kokoro) and os.path.exists(voices)
    )
    use_silero = env.get("FSVA_VAD", "silero") == "silero" and os.path.exists(silero)
    if not use_kokoro and shutil.which("say") is None:
        raise SystemExit(
            "no TTS: set FSVA_KOKORO_MODEL and FSVA_KOKORO_VOICES to existing files (docs/real-call.md)"
        )
    logging.getLogger("fsva.worker").warning(
        "providers stt=whisper:%s llm=ollama:%s tts=%s vad=%s",
        stt_model,
        llm_model,
        "kokoro" if use_kokoro else "FALLBACK macOS say",
        "silero" if use_silero else "FALLBACK energy",
    )
    # load and warm now: a model load or first-use setup inside the first call would stall it
    warming: list[Any] = [WhisperStt(stt_model, cpu_threads=threads)]
    if use_kokoro:
        warming.append(KokoroTts(kokoro, voices))
    warm_up(*warming)
    return with_deadlines(
        Providers(
            stt=lambda: WhisperStt(stt_model, cpu_threads=threads),
            llm=lambda: OllamaLlm(llm_model, ollama),
            tts=(lambda: KokoroTts(kokoro, voices, env.get("FSVA_KOKORO_VOICE", "af_heart")))
            if use_kokoro
            else SayTts,
            vad=(lambda: SileroVad(silero)) if use_silero else EnergyVad,
        ),
        RealClock(),
        env,
    )
