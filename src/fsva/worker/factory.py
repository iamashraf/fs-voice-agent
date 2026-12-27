"""Build one Session per call from provider factories. The only place that wires real or fake models."""

from __future__ import annotations

import logging
import math
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from fsva.agents.definition import Agent
from fsva.clock import Clock, RealClock
from fsva.providers.base import LanguageModel, SpeechToText, TextToSpeech
from fsva.providers.deadline import DeadlineStt, DeadlineTts
from fsva.providers.fakes import FakeLlm, FakeStt, FakeTts, RuleLlm, ScriptedStt
from fsva.providers.local import warm_up
from fsva.registry import Registry, select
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


EngineCtor = Callable[[Agent, LanguageModel, Clock, str, logging.Logger | None], ReplyEngine]
ENGINES: Registry[EngineCtor] = Registry("engine")


def _plain(
    agent: Agent, llm: LanguageModel, clock: Clock, call_id: str, logger: logging.Logger | None
) -> ReplyEngine:
    return PlainReplyEngine(llm, agent, clock=clock, call_id=call_id, logger=logger)


def _langgraph(
    agent: Agent, llm: LanguageModel, clock: Clock, call_id: str, logger: logging.Logger | None
) -> ReplyEngine:
    from fsva.replies.langgraph_engine import LangGraphReplyEngine  # optional extra

    return LangGraphReplyEngine(agent.engine, llm, agent, clock=clock, call_id=call_id)


ENGINES.register("plain", _plain)
ENGINES.register("langgraph", _langgraph)


def make_engine(
    agent: Agent, llm: LanguageModel, clock: Clock, call_id: str, logger: logging.Logger | None = None
) -> ReplyEngine:
    """agent.engine is a registered name; anything else is a compiled graph for the langgraph engine."""
    name = agent.engine if isinstance(agent.engine, str) else "langgraph"
    return ENGINES.get(name)(agent, llm, clock, call_id, logger)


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


# Each provider registry maps a name to a function: env -> factory that builds one instance per call.
STT: Registry[Callable[[Mapping[str, str]], Callable[[], SpeechToText]]] = Registry("stt")
LLM: Registry[Callable[[Mapping[str, str]], Callable[[], LanguageModel]]] = Registry("llm")
TTS: Registry[Callable[[Mapping[str, str]], Callable[[], TextToSpeech]]] = Registry("tts")
VAD: Registry[Callable[[Mapping[str, str]], Callable[[], Vad]]] = Registry("vad")


def _whisper(env: Mapping[str, str]) -> Callable[[], SpeechToText]:
    from fsva.providers.local import WhisperStt

    model, threads = env.get("FSVA_WHISPER_MODEL", "base.en"), int(env.get("FSVA_WHISPER_THREADS", "4"))
    return lambda: WhisperStt(model, cpu_threads=threads)


def _ollama(env: Mapping[str, str]) -> Callable[[], LanguageModel]:
    from fsva.providers.local import OllamaLlm

    model, url = (
        env.get("FSVA_OLLAMA_MODEL", "llama3.2"),
        env.get("FSVA_OLLAMA_URL", "http://localhost:11434"),
    )
    return lambda: OllamaLlm(model, url)


def _say(env: Mapping[str, str]) -> Callable[[], TextToSpeech]:
    from fsva.providers.local import SayTts

    if shutil.which("say") is None:
        raise SystemExit(
            "no TTS: set FSVA_KOKORO_MODEL and FSVA_KOKORO_VOICES to existing files (docs/real-call.md)"
        )
    return SayTts


def _kokoro(env: Mapping[str, str]) -> Callable[[], TextToSpeech]:
    from fsva.providers.local import KokoroTts

    model, voices = env.get("FSVA_KOKORO_MODEL", ""), env.get("FSVA_KOKORO_VOICES", "")
    if not (os.path.exists(model) and os.path.exists(voices)):
        logging.getLogger("fsva.worker").warning("tts FALLBACK macOS say: Kokoro files not found")
        return _say(env)
    voice = env.get("FSVA_KOKORO_VOICE", "af_heart")
    return lambda: KokoroTts(model, voices, voice)


def _silero(env: Mapping[str, str]) -> Callable[[], Vad]:
    from fsva.turn.vad import SileroVad

    path = env.get("FSVA_SILERO_MODEL", "models/silero_vad.onnx")
    if not os.path.exists(path):
        logging.getLogger("fsva.worker").warning("vad FALLBACK energy: Silero model not found")
        return EnergyVad
    return lambda: SileroVad(path)


STT.register("whisper", _whisper)
LLM.register("ollama", _ollama)
TTS.register("kokoro", _kokoro)
TTS.register("say", _say)
VAD.register("silero", _silero)
VAD.register("energy", lambda env: EnergyVad)


def local_providers(env: Mapping[str, str]) -> Providers:
    """Local default: no keys. FSVA_STT/LLM/TTS/VAD pick each piece by registered name."""
    stt, llm = select(STT, "FSVA_STT", "whisper", env)(env), select(LLM, "FSVA_LLM", "ollama", env)(env)
    tts, vad = select(TTS, "FSVA_TTS", "kokoro", env)(env), select(VAD, "FSVA_VAD", "silero", env)(env)
    # load and warm now: a model load or first-use setup inside the first call would stall it
    stt_m, tts_m, vad_m = stt(), tts(), vad()
    logging.getLogger("fsva.worker").warning(  # classes, not names: a fallback may have replaced the choice
        "providers stt=%s llm=%s tts=%s vad=%s",
        type(stt_m).__name__,
        env.get("FSVA_LLM", "ollama"),
        type(tts_m).__name__,
        type(vad_m).__name__,
    )
    warm_up(*[m for m in (stt_m, tts_m) if hasattr(m, "warm")])
    return with_deadlines(Providers(stt=stt, llm=llm, tts=tts, vad=vad), RealClock(), env)
