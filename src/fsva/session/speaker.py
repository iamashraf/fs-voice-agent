"""Produces a reply's audio: runs the engine or a fixed line through TTS and posts to the inbox."""

from __future__ import annotations

import asyncio
import logging

from fsva.audio import resample
from fsva.inbox import Inbox
from fsva.metrics.log import log_event
from fsva.providers.base import TextToSpeech
from fsva.replies.base import ReplyEngine, ReplyRequest, TextDelta
from fsva.replies.sentences import SentenceSplitter
from fsva.session.events import (
    Spawn,
    _Audio,
    _Failed,
    _Finished,
    _FirstToken,
    _Note,
    _SentenceDone,
    _TtsFailed,
)


class ReplyProducer:
    def __init__(  # noqa: PLR0913  keyword-only wiring of one collaborator set
        self,
        *,
        engine: ReplyEngine,
        tts: TextToSpeech,
        inbox: Inbox,
        rate: int,
        log: logging.Logger,
        call_id: str,
        spawn: Spawn,
    ):
        self._engine, self._tts, self._inbox, self._rate = engine, tts, inbox, rate
        self._log, self._call_id, self._spawn = log, call_id, spawn

    def start_engine(self, turn_id: int, req: ReplyRequest) -> asyncio.Task[None]:
        return self._spawn(self._run_engine(turn_id, req))

    def start_fixed(self, turn_id: int, text: str) -> asyncio.Task[None]:
        return self._spawn(self._run_fixed(turn_id, text))

    async def _run_fixed(self, turn_id: int, text: str) -> None:
        sp = SentenceSplitter()
        try:
            for i, part in enumerate(sp.push(text + " ") + sp.flush()):
                await self._synth(turn_id, i, part)
            self._inbox.put(_Finished(turn_id))
        except _TtsFailed as e:
            self._inbox.put(_Failed(turn_id, "tts", str(e)))

    async def _run_engine(self, turn_id: int, req: ReplyRequest) -> None:
        index = 0
        for attempt in (1, 2):
            splitter, noted = SentenceSplitter(), False
            try:
                first = True
                async for ev in self._engine.reply(req):
                    if isinstance(ev, TextDelta):
                        if first:
                            self._inbox.put(_FirstToken(turn_id))
                            first = False
                        for sentence in splitter.push(ev.text):
                            await self._synth(turn_id, index, sentence)
                            index += 1
                    else:
                        noted = True
                        self._inbox.put(_Note(turn_id, ev))
                for sentence in splitter.flush():
                    await self._synth(turn_id, index, sentence)
                    index += 1
                self._inbox.put(_Finished(turn_id))
                return
            except _TtsFailed as e:
                self._inbox.put(_Failed(turn_id, "tts", str(e)))
                return
            except Exception as e:  # LLM/engine error: one retry if nothing was said yet
                log_event(
                    self._log,
                    "llm_error",
                    call_id=self._call_id,
                    turn_id=turn_id,
                    attempt=attempt,
                    error=type(e).__name__,
                )
                if attempt == 2 or index > 0 or noted:
                    self._inbox.put(_Failed(turn_id, "llm", type(e).__name__))
                    return

    async def _synth(self, turn_id: int, index: int, text: str) -> None:
        log_event(
            self._log,
            "tts_chunk",
            call_id=self._call_id,
            turn_id=turn_id,
            index=index,
            words=len(text.split()),
        )
        for attempt in (1, 2):
            got = False
            try:
                async for chunk in self._tts.speak(text):
                    pcm = resample(chunk, self._tts.sample_rate, self._rate)
                    if pcm:
                        got = True
                        self._inbox.put(_Audio(turn_id, index, text, pcm))
                break
            except Exception as e:
                log_event(
                    self._log,
                    "tts_error",
                    call_id=self._call_id,
                    turn_id=turn_id,
                    attempt=attempt,
                    error=type(e).__name__,
                )
                if attempt == 2 or got:
                    raise _TtsFailed(type(e).__name__) from e
        self._inbox.put(_SentenceDone(turn_id, index, text))
