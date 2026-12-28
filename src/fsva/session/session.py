"""One actor per call (spec section 5).

A single task owns all session state and handles events from one queue. STT, LLM and
TTS run as separate tasks and only post events. Every reply event carries its turn_id;
events from an old turn are ignored.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from fsva.agents.definition import Agent
from fsva.audio import frame_bytes, ms_bytes, pcm_ms, rms_dbfs
from fsva.clock import Clock
from fsva.hold import HOLD_S_BY_PATH
from fsva.inbox import Inbox
from fsva.metrics.log import LOGGER, failure, log_event, redact
from fsva.providers.base import SpeechToText, TextToSpeech
from fsva.reasons import Reason, log_reason
from fsva.replies.actions import ActionSpec, allowed_destination, spec_for
from fsva.replies.base import (
    CallAction,
    Message,
    ReplyEngine,
    ReplyRequest,
    StateUpdate,
    ToolFinished,
    ToolStarted,
)
from fsva.session.backchannel import is_backchannel
from fsva.session.events import (
    _Audio,
    _Failed,
    _Finished,
    _FirstToken,
    _Note,
    _Reply,
    _ReplyMsg,
    _Sentence,
    _SentenceDone,
    _Stt,
    _Timer,
)
from fsva.session.history import INTERRUPTED, SpokenSentence, heard_text
from fsva.session.speaker import ReplyProducer
from fsva.session.timers import Timers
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
    reconnect_hold_s: float = HOLD_S_BY_PATH["earshot"]  # the worker passes its transport's own
    cancel_wait_s: float = 0.5
    close_wait_s: float = 3.0
    inbox_audio: int = 250  # 5 s of 20 ms frames
    still_there: str = "Are you still there?"
    goodbye: str = "Thanks for calling. Goodbye."
    apology: str = "Sorry, I am having trouble. Let me connect you to someone."
    log_transcripts: bool = False


class Session:
    def __init__(  # noqa: PLR0913  one actor owns every collaborator; a parameter object would only rename them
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
        self._speaker = ReplyProducer(
            engine=engine,
            tts=tts,
            inbox=self._inbox,
            rate=self._rate,
            log=self._log,
            call_id=self.call_id,
            spawn=self._spawn,
        )
        self._timers = Timers(clock, self._inbox, self._spawn)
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
        self._timers.set("max_agent", self.s.max_agent_s)
        self._speak_fixed(self.agent.greeting)
        try:
            while self._end is None:
                await self._handle(await self._inbox.get())
        except Exception as e:
            log_event(self._log, "session_failed", call_id=self.call_id, **failure(e))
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

    async def _handle(self, ev: object) -> None:  # noqa: C901  single-actor state machine: one dispatch over the event types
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
            if self._timers.due(ev):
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
            self._timers.cancel("no_answer", "ack_wait")
            self._no_answer_tries = 0
            if self.state is State.THINKING:
                self._hold = True  # keep the LLM running, hold its audio
            return True
        if sig is Signal.SPEECH_RESUME:
            self._epoch += 1
            self._commit_wanted = None
            self._timers.cancel("ack_wait")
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
                self._timers.set("ack_wait", max(0.0, self.s.ack_wait_s - self._tracker.silence_ms / 1000))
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
            log_event(self._log, "stt_error", call_id=self.call_id, error=type(e).__name__)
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
            await self._send_and_check()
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
        self._timers.cancel("no_answer")
        fields: dict[str, Any] = {"text": redact(text)} if self.s.log_transcripts else {}
        log_event(self._log, "turn_committed", call_id=self.call_id, turn_id=r.turn_id, **fields)
        req = ReplyRequest(r.turn_id, tuple(self.history), dict(self.engine_state))
        r.task = self._speaker.start_engine(r.turn_id, req)

    def _speak_fixed(self, text: str, action: CallAction | None = None, forced: bool = False) -> None:
        self._turn_id += 1
        r = _Reply(self._turn_id, fixed=True, forced=forced, action=action)
        r.marks["turn_committed"] = self.clock.now()
        self._reply, self.state, self._hold, self._speaking_since = r, State.SPEAKING, False, None
        r.task = self._speaker.start_fixed(r.turn_id, text)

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
            await self._send_and_check()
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

    def _mark_heard(self, s: _Sentence, position_ms: int) -> None:
        s.heard_ms = max(s.heard_ms, pcm_ms(s.start, self._rate) + position_ms)

    async def _on_played(self, ev: Played) -> None:
        s = self._uids.get(ev.utterance_id)
        if s is None:
            return  # cleared or finished utterance: ignore, even if it was already queued
        self._mark_heard(s, ev.position_ms)
        if self._reply is not None and ev.position_ms > 0:
            self._reply.marks.setdefault("audio_heard", self.clock.now())
        if self._played_full(s):
            self._uids.pop(ev.utterance_id, None)
        await self._check_done()

    def _apply_heard(self, plays: Sequence[Played]) -> None:
        for p in plays:
            s = self._uids.get(p.utterance_id)
            if s is not None:
                self._mark_heard(s, p.position_ms)
        self._uids.clear()
        if self._reply is not None:
            for s in self._reply.sentences:
                s.uid, s.finish_sent = None, False

    async def _send_and_check(self) -> None:
        await self._send_pending()
        await self._check_done()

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
            self._timers.set("long_barge", self.s.long_barge_s)

    def _asked_question(self) -> bool:
        r = self._reply
        heard = [s for s in r.sentences if s.heard_ms > 0] if r else []
        return bool(heard) and heard[-1].text.rstrip().endswith("?")

    async def _resume(self) -> None:
        self._timers.cancel("long_barge", "ack_wait")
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
        await self._send_and_check()

    async def _real_interrupt(self) -> None:
        self._timers.cancel("long_barge", "ack_wait")
        await self._cancel_reply(save_heard=True)
        self.state = State.LISTENING
        await self._try_commit()

    # --- keypad ----------------------------------------------------------------------
    async def _on_dtmf(self, digit: str) -> None:
        if self.state is State.CLOSING or (self._reply is not None and self._reply.forced):
            return
        if self._reply is not None:  # keypresses interrupt immediately
            self._timers.cancel("long_barge", "ack_wait")
            await self._cancel_reply(save_heard=True)
            self._hold = False
            self.state = State.LISTENING
        self._timers.cancel("no_answer")
        if digit == "#":
            await self._commit_digits()
            return
        self._dtmf += digit
        self._timers.set("dtmf", self.s.dtmf_gap_s)

    async def _commit_digits(self) -> None:
        self._timers.cancel("dtmf")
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
        self._timers.cancel("no_answer")
        self._timers.set("reconnect_hold", self.s.reconnect_hold_s)
        log_event(self._log, "connection_lost", call_id=self.call_id)

    async def _on_restored(self) -> None:
        if not self._lost:
            return
        self._lost = False
        self._timers.cancel("reconnect_hold")
        log_event(self._log, "connection_restored", call_id=self.call_id)
        r = self._reply
        if r is not None and self._uids:
            self._apply_heard(await self.audio.clear())
            for s in r.sentences:
                s.resume_ms = s.heard_ms  # resume from the last known heard position
        await self._send_and_check()
        if self.state is State.LISTENING and not self._user_open:
            self._arm_no_answer()

    # --- timers -----------------------------------------------------------------------
    def _arm_no_answer(self) -> None:
        if not self._lost and self.state is State.LISTENING:
            self._timers.set("no_answer", self.s.no_answer_s)

    async def _on_timer(self, name: str) -> None:  # noqa: C901  single-actor state machine: one branch per timer name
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

    # --- actions and teardown ------------------------------------------------------------
    async def _act(self, action: CallAction) -> None:
        self.state = State.CLOSING
        self._timers.cancel_all()
        self._closing_reason = EndReason.HANGUP
        dest = allowed_destination(action.destination, self.agent)  # never log what the model made up
        log_event(self._log, "call_action", call_id=self.call_id, kind=action.kind, destination=dest)
        spec: ActionSpec | None = None  # None only if the lookup itself failed
        try:
            spec = spec_for(action.kind)
            if why := spec.reason(action, self.agent):
                log_reason(self._log, why[0], call_id=self.call_id, **why[1])
            await spec.run(self.control, action.destination, self.agent)
            self._closing_reason = EndReason(spec.end_reason or self._closing_reason.value)
        except Exception as e:
            log_event(self._log, "call_action_failed", call_id=self.call_id, error=type(e).__name__)
            if spec and spec.on_refused_speak_goodbye:  # refused: do not strand the caller
                self._speak_fixed(self.s.goodbye, CallAction("hangup"), forced=True)
                return
        self._timers.set("close_wait", self.s.close_wait_s)

    async def _safe_fallback(self) -> None:
        log_reason(self._log, Reason.WORKER_FALLBACK, call_id=self.call_id)
        try:
            await asyncio.wait_for(self.control.transfer(self.agent.fallback), 2.0)
        except Exception as e:
            log_event(self._log, "fallback_failed", call_id=self.call_id, error=type(e).__name__)

    async def _shutdown(self) -> None:
        self.state = State.CLOSING
        self._timers.cancel_all()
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
        log_event(self._log, "session_task_failed", call_id=self.call_id, **failure(exc))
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
