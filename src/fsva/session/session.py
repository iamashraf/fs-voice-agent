"""One actor per call (spec section 5).

A single task owns all session state and handles events from one queue. STT, LLM and
TTS run as separate tasks and only post events. Every reply event carries its turn_id;
events from an old turn are ignored.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from fsva.agents.definition import TRANSFER_TOOL, Agent
from fsva.audio import frame_bytes, ms_bytes, pcm_ms, resample, rms_dbfs
from fsva.clock import Clock
from fsva.inbox import Inbox
from fsva.metrics.log import LOGGER, log_event, redact
from fsva.providers.base import SpeechToText, TextToSpeech
from fsva.reasons import Reason, log_reason
from fsva.replies.base import (
    CallAction,
    Message,
    ReplyEngine,
    ReplyEvent,
    ReplyRequest,
    StateUpdate,
    TextDelta,
    ToolFinished,
    ToolStarted,
)
from fsva.replies.sentences import SentenceSplitter
from fsva.session.history import INTERRUPTED, SpokenSentence, heard_text
from fsva.transport.base import (
    AudioIn,
    CallAudio,
    CallControl,
    CallEnded,
    ConnectionLost,
    ConnectionRestored,
    Dtmf,
    EndReason,
    Played,
)
from fsva.turn.endpoint import EndOfTurn, Signal, SpeechTracker, TurnSettings
from fsva.turn.vad import Vad


class State(Enum):
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    MAYBE_INTERRUPTED = "maybe_interrupted"
    CLOSING = "closing"


@dataclass(frozen=True)
class SessionSettings:
    barge_min_ms: int = 250
    barge_guard_ms: int = 500
    ack_wait_s: float = 2.0  # no words this long after speech ends: resume
    long_barge_s: float = 1.5  # still talking this long after the barge: real
    no_answer_s: float = 8.0
    no_answer_tries: int = 2
    max_agent_s: float = 900.0
    dtmf_gap_s: float = 2.0
    reconnect_hold_s: float = 9.0
    cancel_wait_s: float = 0.5
    close_wait_s: float = 3.0
    inbox_audio: int = 250  # 5 s of 20 ms frames
    still_there: str = "Are you still there?"
    goodbye: str = "Thanks for calling. Goodbye."
    apology: str = "Sorry, I am having trouble. Let me connect you to someone."
    log_transcripts: bool = False


_BACKCHANNEL = frozenset(
    {"uh", "huh", "mhm", "mm", "hmm", "yeah", "yes", "ok", "okay", "right", "yep", "sure"}
)
_ANSWERS = frozenset({"yeah", "yes", "ok", "okay", "right", "yep", "sure"})


def is_backchannel(text: str, after_question: bool) -> bool:
    """English only. After a question, yes/ok are real answers, not acknowledgements."""
    words = re.findall(r"[a-z]+", text.lower())
    allowed = _BACKCHANNEL - _ANSWERS if after_question else _BACKCHANNEL
    return bool(words) and all(w in allowed for w in words)


# --- events posted by the session's own tasks ------------------------------------------
@dataclass(frozen=True)
class _Stt:
    epoch: int
    text: str


@dataclass(frozen=True)
class _Audio:
    turn_id: int
    index: int
    text: str
    pcm: bytes


@dataclass(frozen=True)
class _SentenceDone:
    turn_id: int
    index: int
    text: str


@dataclass(frozen=True)
class _Note:
    turn_id: int
    event: ReplyEvent


@dataclass(frozen=True)
class _FirstToken:
    turn_id: int


@dataclass(frozen=True)
class _Finished:
    turn_id: int


@dataclass(frozen=True)
class _Failed:
    turn_id: int
    stage: str
    error: str


@dataclass(frozen=True)
class _Timer:
    name: str
    gen: int


_ReplyMsg = _Audio | _SentenceDone | _Note | _FirstToken | _Finished | _Failed


class _TtsFailed(Exception):
    pass


@dataclass
class _Sentence:
    index: int
    text: str
    pcm: bytearray = field(default_factory=bytearray)  # kept until fully played
    tts_done: bool = False
    uid: str | None = None
    start: int = 0  # byte offset where the current utterance starts
    sent: int = 0  # bytes handed to the transport so far (absolute offset)
    finish_sent: bool = False
    heard_ms: int = 0
    resume_ms: int = 0


@dataclass
class _Reply:
    turn_id: int
    fixed: bool = False
    forced: bool = False  # final goodbye: not interruptible
    task: asyncio.Task[None] | None = None
    sentences: list[_Sentence] = field(default_factory=list)
    done: bool = False
    action: CallAction | None = None
    state: Mapping[str, Any] | None = None
    gen: int = 0
    marks: dict[str, float] = field(default_factory=dict)

    def sentence(self, index: int, text: str) -> _Sentence:
        while len(self.sentences) <= index:
            self.sentences.append(_Sentence(len(self.sentences), ""))
        s = self.sentences[index]
        s.text = s.text or text
        return s


class Session:
    def __init__(
        self,
        *,
        agent: Agent,
        audio: CallAudio,
        control: CallControl,
        stt: SpeechToText,
        tts: TextToSpeech,
        engine: ReplyEngine,
        vad: Vad,
        eot: EndOfTurn,
        clock: Clock,
        settings: SessionSettings | None = None,
        turn: TurnSettings | None = None,
        logger: logging.Logger | None = None,
    ):
        self.agent, self.audio, self.control = agent, audio, control
        self.stt, self.tts, self.engine, self.vad, self.eot, self.clock = stt, tts, engine, vad, eot, clock
        self.s = settings or SessionSettings()
        turn = turn or TurnSettings()
        self.call_id = audio.info.call_id
        self._rate = audio.info.sample_rate
        self._fb = frame_bytes(self._rate)
        self._log = logger or logging.getLogger(LOGGER + ".session")
        self.state = State.SPEAKING
        self.history: list[Message] = []
        self.engine_state: dict[str, Any] = {}
        self.turn_metrics: list[dict[str, Any]] = []
        self.interruptions = 0
        self._inbox = Inbox(self.s.inbox_audio)
        self._tracker = SpeechTracker(turn, vad.window_ms)
        self._preroll: deque[bytes] = deque(maxlen=max(1, turn.preroll_ms // 20))
        self._turn_id = 0
        self._reply: _Reply | None = None
        self._uids: dict[str, _Sentence] = {}
        self._epoch = 0
        self._user_open = False
        self._transcript: _Stt | None = None
        self._transcript_at = 0.0
        self._stt_task: asyncio.Task[None] | None = None
        self._stt_again = False
        self._commit_wanted: str | None = None
        self._carry = ""
        self._hold = False
        self._lost = False
        self._speaking_since: float | None = None
        self._speech_end_at: float | None = None
        self._levels: list[float] = []
        self._no_answer_tries = 0
        self._dtmf = ""
        self._timers: dict[str, asyncio.Task[None]] = {}
        self._gens: dict[str, int] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._end: EndReason | None = None
        self._fallback_tried = False
        self._closing_reason = EndReason.HANGUP

    @property
    def dropped_frames(self) -> int:
        return self._inbox.dropped

    # --- main loop ---------------------------------------------------------------
    async def run(self) -> EndReason:
        self._spawn(self._pump())
        self._set_timer("max_agent", self.s.max_agent_s)
        self._speak_fixed(self.agent.greeting)
        try:
            while self._end is None:
                await self._handle(await self._inbox.get())
        except Exception:
            self._log.exception("session failed call_id=%s", self.call_id)
            self._end = EndReason.ERROR
            await self._safe_fallback()
        finally:
            await self._shutdown()
        log_event(
            self._log,
            "call_end",
            call_id=self.call_id,
            reason=self._end.value,
            turns=self._turn_id,
            interruptions=self.interruptions,
            dropped_frames=self.dropped_frames,
        )
        return self._end

    async def _pump(self) -> None:
        async for ev in self.audio.events():
            self._inbox.put(ev)

    async def _handle(self, ev: object) -> None:
        if isinstance(ev, AudioIn):
            await self._on_audio(ev)
        elif isinstance(ev, Played):
            await self._on_played(ev)
        elif isinstance(ev, Dtmf):
            await self._on_dtmf(ev.digit)
        elif isinstance(ev, ConnectionLost):
            self._on_lost()
        elif isinstance(ev, ConnectionRestored):
            await self._on_restored()
        elif isinstance(ev, CallEnded):
            self._end = ev.reason
        elif isinstance(ev, _Stt):
            await self._on_transcript(ev)
        elif isinstance(ev, _Timer):
            if self._gens.get(ev.name) == ev.gen:
                self._timers.pop(ev.name, None)
                await self._on_timer(ev.name)
        elif isinstance(ev, _ReplyMsg):
            r = self._reply
            if r is not None and ev.turn_id == r.turn_id:
                await self._on_reply_msg(r, ev)

    # --- caller audio and turn-taking --------------------------------------------
    async def _on_audio(self, ev: AudioIn) -> None:
        if self.state is State.CLOSING:
            return
        self._preroll.append(ev.pcm)
        opened = False
        for prob in await self.vad.process(ev.pcm):
            for sig in self._tracker.window(prob):
                opened = await self._on_signal(sig) or opened
        if self._user_open and not opened:
            await self.stt.push(ev.pcm)
        if self._tracker.speaking and self._tracker.voiced:
            self._levels.append(rms_dbfs(ev.pcm))
            if self.state is State.SPEAKING:
                await self._check_barge()

    async def _on_signal(self, sig: Signal) -> bool:
        if sig is Signal.SPEECH_START:
            self._epoch += 1
            self._user_open = True
            self._transcript, self._commit_wanted, self._levels = None, None, []
            await self.stt.reset()
            for f in self._preroll:
                await self.stt.push(f)
            self._cancel_timer("no_answer")
            self._cancel_timer("ack_wait")
            self._no_answer_tries = 0
            if self.state is State.THINKING:
                self._hold = True  # keep the LLM running, hold its audio
            return True
        if sig is Signal.SPEECH_RESUME:
            self._epoch += 1
            self._commit_wanted = None
            self._cancel_timer("ack_wait")
            if self.state is State.THINKING:
                self._hold = True
            return False
        if sig is Signal.TRANSCRIBE:
            self._speech_end_at = self.clock.now() - self._tracker.silence_ms / 1000
            if self.state is State.SPEAKING:
                await self._close_user_turn()  # too short to interrupt: remove it from STT
                return False
            self._request_transcript()
            if self.state is State.MAYBE_INTERRUPTED:
                self._set_timer("ack_wait", max(0.0, self.s.ack_wait_s - self._tracker.silence_ms / 1000))
            return False
        self._commit_wanted = "force" if sig is Signal.COMMIT_FORCE else "check"
        await self._try_commit()
        return False

    def _request_transcript(self) -> None:
        if self._stt_task is not None and not self._stt_task.done():
            self._stt_again = True  # never two transcriptions at once
            return
        self._stt_task = self._spawn(self._transcribe(self._epoch))

    async def _transcribe(self, epoch: int) -> None:
        try:
            text = await self.stt.transcribe()
        except Exception as e:
            log_event(self._log, "stt_error", call_id=self.call_id, error=repr(e))
            text = ""
        self._inbox.put(_Stt(epoch, text))

    async def _on_transcript(self, ev: _Stt) -> None:
        self._stt_task = None
        if self._stt_again:
            self._stt_again = False
            self._request_transcript()
        if not self._user_open or ev.epoch != self._epoch:
            return
        self._transcript, self._transcript_at = ev, self.clock.now()
        text = ev.text.strip()
        if self.state is State.MAYBE_INTERRUPTED:
            if text:
                if is_backchannel(text, self._asked_question()):
                    await self._resume()
                else:
                    await self._real_interrupt()
            return
        if self.state is State.THINKING and self._hold and text:
            # Caller adds words: drop the reply, join the words into ONE user message.
            await self._cancel_reply(save_heard=False)
            if self.history and self.history[-1].role == "user":
                self._carry = self.history.pop().content
            self._hold = False
            self.state = State.LISTENING
        await self._try_commit()

    async def _try_commit(self) -> None:
        if self._commit_wanted is None or not self._user_open:
            return
        if self.state not in (State.LISTENING, State.THINKING):
            return
        t = self._transcript
        if t is None or t.epoch != self._epoch:
            return  # wait for a transcript that covers all speech
        text = t.text.strip()
        if self._commit_wanted == "check" and text and await self.eot.judge(b"", text) < 0.5:
            return  # looks unfinished: wait for max_pause
        await self._close_user_turn()
        if self.state is State.THINKING:  # held reply and no words (a cough): release it
            self._hold = False
            await self._send_pending()
            await self._check_done()
            return
        text, self._carry = f"{self._carry} {text}".strip(), ""
        if not text:
            self._arm_no_answer()  # empty turn: no LLM call
            return
        self._start_reply(text)

    async def _close_user_turn(self) -> None:
        self._user_open = False
        self._transcript, self._commit_wanted = None, None
        self._tracker.reset()
        await self.stt.reset()

    # --- replies -------------------------------------------------------------------
    def _start_reply(self, text: str) -> None:
        now = self.clock.now()
        self.history.append(Message("user", text))
        self._turn_id += 1
        r = _Reply(self._turn_id)
        r.marks.update(
            speech_end=self._speech_end_at or now, stt_final=self._transcript_at or now, turn_committed=now
        )
        self._reply, self.state, self._hold, self._speaking_since = r, State.THINKING, False, None
        self._cancel_timer("no_answer")
        fields: dict[str, Any] = {"text": redact(text)} if self.s.log_transcripts else {}
        log_event(self._log, "turn_committed", call_id=self.call_id, turn_id=r.turn_id, **fields)
        req = ReplyRequest(r.turn_id, tuple(self.history), dict(self.engine_state))
        r.task = self._spawn(self._run_engine(r.turn_id, req))

    def _speak_fixed(self, text: str, action: CallAction | None = None, forced: bool = False) -> None:
        self._turn_id += 1
        r = _Reply(self._turn_id, fixed=True, forced=forced, action=action)
        r.marks["turn_committed"] = self.clock.now()
        self._reply, self.state, self._hold, self._speaking_since = r, State.SPEAKING, False, None
        r.task = self._spawn(self._run_fixed(r.turn_id, text))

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
                async for ev in self.engine.reply(req):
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
                    call_id=self.call_id,
                    turn_id=turn_id,
                    attempt=attempt,
                    error=repr(e),
                )
                if attempt == 2 or index > 0 or noted:
                    self._inbox.put(_Failed(turn_id, "llm", repr(e)))
                    return

    async def _synth(self, turn_id: int, index: int, text: str) -> None:
        for attempt in (1, 2):
            got = False
            try:
                async for chunk in self.tts.speak(text):
                    pcm = resample(chunk, self.tts.sample_rate, self._rate)
                    if pcm:
                        got = True
                        self._inbox.put(_Audio(turn_id, index, text, pcm))
                break
            except Exception as e:
                log_event(
                    self._log,
                    "tts_error",
                    call_id=self.call_id,
                    turn_id=turn_id,
                    attempt=attempt,
                    error=repr(e),
                )
                if attempt == 2 or got:
                    raise _TtsFailed(repr(e)) from e
        self._inbox.put(_SentenceDone(turn_id, index, text))

    async def _on_reply_msg(self, r: _Reply, ev: _ReplyMsg) -> None:
        now = self.clock.now()
        if isinstance(ev, _Audio):
            r.sentence(ev.index, ev.text).pcm += ev.pcm
            r.marks.setdefault("tts_first_audio", now)
            await self._send_pending()
        elif isinstance(ev, _SentenceDone):
            s = r.sentence(ev.index, ev.text)
            s.pcm += b"\x00" * (-len(s.pcm) % self._fb)  # whole frames only, or the end never plays
            s.tts_done = True
            await self._send_pending()
            await self._check_done()
        elif isinstance(ev, _FirstToken):
            r.marks.setdefault("llm_first_token", now)
        elif isinstance(ev, _Note):
            e = ev.event
            if isinstance(e, CallAction):
                r.action = e
            elif isinstance(e, StateUpdate):
                r.state = e.state
                if e.durable:
                    self.engine_state = dict(e.state)
            elif isinstance(e, ToolStarted | ToolFinished):
                ok = e.ok if isinstance(e, ToolFinished) else None
                log_event(self._log, "tool", call_id=self.call_id, turn_id=r.turn_id, name=e.name, ok=ok)
        elif isinstance(ev, _Finished):
            r.done = True
            await self._check_done()
        else:
            await self._on_failed(r, ev)

    async def _on_failed(self, r: _Reply, ev: _Failed) -> None:
        log_event(
            self._log, "reply_failed", call_id=self.call_id, turn_id=r.turn_id, stage=ev.stage, error=ev.error
        )
        await self._cancel_reply(save_heard=True)
        fallback = CallAction("transfer", self.agent.fallback)
        if (r.fixed and r.action is not None and r.action.kind == "hangup") or self._fallback_tried:
            await self._act(CallAction("hangup"))  # goodbye or second fallback failed: stop trying, hang up
        elif ev.stage == "tts" or r.fixed:
            self._fallback_tried = True
            await self._act(fallback)  # TTS down: transfer without speaking
        else:
            self._speak_fixed(self.s.apology, fallback, forced=True)

    # --- playout -------------------------------------------------------------------
    def _played_full(self, s: _Sentence) -> bool:
        return s.tts_done and s.heard_ms >= pcm_ms(len(s.pcm), self._rate)

    async def _send_pending(self) -> None:
        r = self._reply
        if r is None or self.state not in (State.THINKING, State.SPEAKING) or self._hold or self._lost:
            return
        for s in r.sentences:
            if self._played_full(s):
                continue
            if s.uid is None:
                r.gen += 1
                s.uid = f"u{r.turn_id}-{s.index}-{r.gen}"
                s.start = s.sent = min(ms_bytes(s.resume_ms, self._rate) // self._fb * self._fb, len(s.pcm))
                s.finish_sent = False
                self._uids[s.uid] = s
            if len(s.pcm) > s.sent:
                chunk, s.sent = bytes(s.pcm[s.sent :]), len(s.pcm)
                await self.audio.play(s.uid, chunk)
                now = self.clock.now()
                r.marks.setdefault("audio_sent", now)
                if self._speaking_since is None:
                    self._speaking_since = now
                if self.state is State.THINKING:
                    self.state = State.SPEAKING
            if not s.tts_done:
                return
            if not s.finish_sent:
                s.finish_sent = True
                await self.audio.finish(s.uid)

    async def _on_played(self, ev: Played) -> None:
        s = self._uids.get(ev.utterance_id)
        if s is None:
            return  # cleared or finished utterance: ignore, even if it was already queued
        s.heard_ms = max(s.heard_ms, pcm_ms(s.start, self._rate) + ev.position_ms)
        if self._reply is not None and ev.position_ms > 0:
            self._reply.marks.setdefault("audio_heard", self.clock.now())
        if self._played_full(s):
            self._uids.pop(ev.utterance_id, None)
        await self._check_done()

    def _apply_heard(self, plays: Sequence[Played]) -> None:
        for p in plays:
            s = self._uids.get(p.utterance_id)
            if s is not None:
                s.heard_ms = max(s.heard_ms, pcm_ms(s.start, self._rate) + p.position_ms)
        self._uids.clear()
        if self._reply is not None:
            for s in self._reply.sentences:
                s.uid, s.finish_sent = None, False

    async def _check_done(self) -> None:
        r = self._reply
        if r is None or not r.done or self._hold or self.state not in (State.THINKING, State.SPEAKING):
            return
        if all(self._played_full(s) for s in r.sentences):
            await self._finish_reply(r)

    async def _finish_reply(self, r: _Reply) -> None:
        self._reply = None
        self._uids.clear()
        text = " ".join(s.text for s in r.sentences if s.text)
        if text:
            self.history.append(Message("assistant", text))
        if r.state is not None:
            self.engine_state = dict(r.state)
        self._log_turn(r, "completed")
        if r.action is not None:
            await self._act(r.action)  # speak then act: the line was fully played
            return
        self.state = State.LISTENING
        if self._user_open:
            await self._try_commit()
        else:
            self._arm_no_answer()

    async def _cancel_reply(self, save_heard: bool) -> None:
        r = self._reply
        if r is None:
            return
        self._reply = None
        if r.task is not None:
            await self._stop_task(r.task)
        if self._uids:
            self._reply = r
            self._apply_heard(await self.audio.clear())
            self._reply = None
        if save_heard:
            spoken = [
                SpokenSentence(s.text, pcm_ms(len(s.pcm), self._rate), s.heard_ms)
                for s in r.sentences
                if s.text
            ]
            text, complete = heard_text(spoken)
            if text:  # never save unheard text as spoken
                self.history.append(Message("assistant", text if complete else f"{text} {INTERRUPTED}"))
        self._log_turn(r, "cancelled")

    # --- interruption ----------------------------------------------------------------
    async def _check_barge(self) -> None:
        r = self._reply
        if r is None or r.forced or self._speaking_since is None or self._lost:
            return
        spoken_ms = (self.clock.now() - self._speaking_since) * 1000
        if self._tracker.speech_ms >= self.s.barge_min_ms and spoken_ms >= self.s.barge_guard_ms:
            self._apply_heard(await self.audio.clear())
            self.interruptions += 1
            level = max(self._levels) if self._levels else -120.0
            log_event(
                self._log,
                "interruption",
                call_id=self.call_id,
                turn_id=r.turn_id,
                since_agent_ms=int(spoken_ms),
                caller_dbfs=round(level, 1),
            )
            self.state = State.MAYBE_INTERRUPTED
            self._set_timer("long_barge", self.s.long_barge_s)

    def _asked_question(self) -> bool:
        r = self._reply
        heard = [s for s in r.sentences if s.heard_ms > 0] if r else []
        return bool(heard) and heard[-1].text.rstrip().endswith("?")

    async def _resume(self) -> None:
        self._cancel_timer("long_barge")
        self._cancel_timer("ack_wait")
        await self._close_user_turn()
        r = self._reply
        if r is None:
            self.state = State.LISTENING
            self._arm_no_answer()
            return
        for s in r.sentences:
            s.resume_ms = 0  # replay from the START of the interrupted sentence
        self.state, self._speaking_since = State.SPEAKING, None
        log_event(self._log, "resume", call_id=self.call_id, turn_id=r.turn_id)
        await self._send_pending()
        await self._check_done()

    async def _real_interrupt(self) -> None:
        self._cancel_timer("long_barge")
        self._cancel_timer("ack_wait")
        await self._cancel_reply(save_heard=True)
        self.state = State.LISTENING
        await self._try_commit()

    # --- keypad ----------------------------------------------------------------------
    async def _on_dtmf(self, digit: str) -> None:
        if self.state is State.CLOSING or (self._reply is not None and self._reply.forced):
            return
        if self._reply is not None:  # keypresses interrupt immediately
            self._cancel_timer("long_barge")
            self._cancel_timer("ack_wait")
            await self._cancel_reply(save_heard=True)
            self._hold = False
            self.state = State.LISTENING
        self._cancel_timer("no_answer")
        if digit == "#":
            await self._commit_digits()
            return
        self._dtmf += digit
        self._set_timer("dtmf", self.s.dtmf_gap_s)

    async def _commit_digits(self) -> None:
        self._cancel_timer("dtmf")
        digits, self._dtmf = self._dtmf, ""
        if not digits or self.state is not State.LISTENING:
            return
        if self._user_open:
            await self._close_user_turn()
        self._start_reply(f"[keypad] {digits}")

    # --- connection flag --------------------------------------------------------------
    def _on_lost(self) -> None:
        if self._lost:
            return
        self._lost = True
        self._cancel_timer("no_answer")
        self._set_timer("reconnect_hold", self.s.reconnect_hold_s)
        log_event(self._log, "connection_lost", call_id=self.call_id)

    async def _on_restored(self) -> None:
        if not self._lost:
            return
        self._lost = False
        self._cancel_timer("reconnect_hold")
        log_event(self._log, "connection_restored", call_id=self.call_id)
        r = self._reply
        if r is not None and self._uids:
            self._apply_heard(await self.audio.clear())
            for s in r.sentences:
                s.resume_ms = s.heard_ms  # resume from the last known heard position
        await self._send_pending()
        await self._check_done()
        if self.state is State.LISTENING and not self._user_open:
            self._arm_no_answer()

    # --- timers -----------------------------------------------------------------------
    def _arm_no_answer(self) -> None:
        if not self._lost and self.state is State.LISTENING:
            self._set_timer("no_answer", self.s.no_answer_s)

    async def _on_timer(self, name: str) -> None:
        if name == "no_answer" and self.state is State.LISTENING and not self._user_open:
            self._no_answer_tries += 1
            if self._no_answer_tries <= self.s.no_answer_tries:
                self._speak_fixed(self.s.still_there)
            else:
                log_reason(self._log, Reason.NO_ANSWER, call_id=self.call_id)
                self._speak_fixed(self.s.goodbye, CallAction("hangup"), forced=True)
        elif name == "ack_wait" and self.state is State.MAYBE_INTERRUPTED:
            if self._transcript is None or not self._transcript.text.strip():
                await self._resume()
        elif name == "long_barge" and self.state is State.MAYBE_INTERRUPTED and self._tracker.speaking:
            await self._real_interrupt()
        elif name == "dtmf":
            await self._commit_digits()
        elif name == "max_agent" and self.state is not State.CLOSING:
            log_reason(self._log, Reason.CALL_CAP, call_id=self.call_id)
            await self._cancel_reply(save_heard=True)
            if self._user_open:
                await self._close_user_turn()
            self._speak_fixed(self.s.goodbye, CallAction("hangup"), forced=True)
        elif name == "reconnect_hold" and self._lost:
            log_event(self._log, "reconnect_gave_up", call_id=self.call_id)
            log_reason(self._log, Reason.CONNECTION_LOST, call_id=self.call_id)
            self._end = EndReason.LOST
        elif name == "close_wait" and self._end is None:
            self._end = self._closing_reason  # transport never reported the end: do not wait forever

    def _set_timer(self, name: str, seconds: float) -> None:
        self._cancel_timer(name)
        self._timers[name] = self._spawn(self._fire(name, self._gens[name], seconds))

    def _cancel_timer(self, name: str) -> None:
        self._gens[name] = self._gens.get(name, 0) + 1
        t = self._timers.pop(name, None)
        if t is not None:
            t.cancel()

    async def _fire(self, name: str, gen: int, seconds: float) -> None:
        await self.clock.sleep(seconds)
        self._inbox.put(_Timer(name, gen))

    # --- actions and teardown ------------------------------------------------------------
    async def _act(self, action: CallAction) -> None:
        self.state = State.CLOSING
        for name in list(self._timers):
            self._cancel_timer(name)
        self._closing_reason = EndReason.HANGUP
        log_event(
            self._log, "call_action", call_id=self.call_id, kind=action.kind, destination=action.destination
        )
        if action.kind == "transfer":
            if action.destination == self.agent.fallback:
                log_reason(self._log, Reason.WORKER_FALLBACK, call_id=self.call_id)
            else:
                log_reason(self._log, Reason.TRANSFER, call_id=self.call_id, tool=TRANSFER_TOOL)
        try:
            if action.kind == "transfer":
                await self.control.transfer(action.destination or self.agent.fallback)
                self._closing_reason = EndReason.TRANSFERRED
            else:
                await self.control.hangup()
        except Exception as e:
            log_event(self._log, "call_action_failed", call_id=self.call_id, error=repr(e))
            if action.kind == "transfer":  # refused: do not strand the caller
                self._speak_fixed(self.s.goodbye, CallAction("hangup"), forced=True)
                return
        self._set_timer("close_wait", self.s.close_wait_s)

    async def _safe_fallback(self) -> None:
        log_reason(self._log, Reason.WORKER_FALLBACK, call_id=self.call_id)
        try:
            await asyncio.wait_for(self.control.transfer(self.agent.fallback), 2.0)
        except Exception as e:
            log_event(self._log, "fallback_failed", call_id=self.call_id, error=repr(e))

    async def _shutdown(self) -> None:
        self.state = State.CLOSING
        for name in list(self._timers):
            self._cancel_timer(name)
        if self._reply is not None:
            self._log_turn(self._reply, "cancelled")
            self._reply = None
        tasks = [t for t in self._tasks if not t.done() and t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=self.s.cancel_wait_s)

    async def _stop_task(self, task: asyncio.Task[Any]) -> None:
        """Cancel network work and wait up to 500 ms; model work in a thread finishes and is ignored."""
        task.cancel()
        await asyncio.wait({task}, timeout=self.s.cancel_wait_s)

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    def _task_done(self, t: asyncio.Task[Any]) -> None:
        self._tasks.discard(t)
        if t.cancelled() or (exc := t.exception()) is None:
            return
        self._log.error("session task failed call_id=%s", self.call_id, exc_info=exc)
        if self._end is None:
            self._end = EndReason.ERROR
            self._inbox.put(_Timer("task_failed", -1))  # wakes the loop; the stale timer is ignored

    def _log_turn(self, r: _Reply, outcome: str) -> None:
        base = r.marks.get("speech_end")
        rec: dict[str, Any] = {
            "call_id": self.call_id,
            "turn_id": r.turn_id,
            "outcome": outcome,
            "fixed": r.fixed,
        }
        if base is not None:
            rec.update({f"{k}_ms": round((v - base) * 1000) for k, v in r.marks.items() if k != "speech_end"})
        self.turn_metrics.append(rec)
        log_event(self._log, "turn", **rec)
