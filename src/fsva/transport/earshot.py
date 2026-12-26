"""EarshotCall: one call over mod_earshot proto=twilio (spec sections 3 and 4).

Implements CallAudio and CallControl. The worker attaches each (re)connected WebSocket.
- Send-ahead: never more than 1000 ms of unplayed audio in FreeSWITCH; the rest waits here.
- Marks: the first after 20 ms of an utterance, then every 100 ms, and one at its end.
- clear: drop our queue, estimate what was heard, send clear plus a fence mark, ignore
  every echo until the fence returns (or 500 ms pass), return the estimate at once.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from fsva.audio import frame_bytes, ms_bytes, mulaw_decode, mulaw_encode, pcm_ms
from fsva.clock import Clock, with_timeout
from fsva.inbox import Inbox
from fsva.metrics.log import LOGGER, log_event
from fsva.transport.base import (
    AudioIn,
    CallEnded,
    CallEvent,
    CallInfo,
    ConnectionLost,
    ConnectionRestored,
    Dtmf,
    EndReason,
    Played,
)

SEND_AHEAD_MS = 1000
FIRST_MARK_MS = 20
MARK_EVERY_MS = 100
FENCE_TIMEOUT_S = 0.5
COMMAND_TIMEOUT_S = 2.0
GAP_FILL_MIN_FRAMES = 3  # tolerate network jitter below this
GAP_FILL_MAX_FRAMES = 450  # 9 s, the reconnect hold


class WireSocket(Protocol):
    async def send(self, text: str) -> None: ...

    async def close(self) -> None: ...


@dataclass
class _Utt:
    uid: str
    queued: bytearray = field(default_factory=bytearray)  # kept in the worker, not sent yet
    sent: int = 0  # bytes sent to FreeSWITCH
    start: int | None = None  # stream byte offset of the first byte
    finished: bool = False
    end_marked: bool = False
    reported: int = 0
    next_mark_ms: int = FIRST_MARK_MS
    seq: int = 0


class EarshotCall:
    def __init__(self, info: CallInfo, clock: Clock, logger: logging.Logger | None = None):
        self._info = info
        self._clock = clock
        self._rate = info.sample_rate
        self._fb = frame_bytes(self._rate)
        self._log = logger or logging.getLogger(LOGGER + ".earshot")
        self._events = Inbox(250)
        self._ws: WireSocket | None = None
        self._utts: dict[str, _Utt] = {}
        self._order: list[str] = []  # utterances with audio left to send, in play order
        self._marks: dict[str, tuple[str, int, int]] = {}  # name -> (uid, utterance ms, stream offset)
        self._stream = 0  # bytes sent since the last clear
        self._anchor = (0, 0.0)  # (stream offset, time it was playing)
        self._fence: str | None = None
        self._fences = 0
        self._await_start = False  # reconnected, no "start" yet: FreeSWITCH is not ready for media
        self._echoes_lost = False  # socket lost: marks still pending will never be echoed
        self._start_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._ticker: asyncio.Task[None] | None = None
        self._fence_timer: asyncio.Task[None] | None = None
        self._cmds = 0
        self._waiters: dict[str, asyncio.Future[bool]] = {}
        self._transferring = False
        self._stopped = False
        self._ended = False
        self._in = bytearray()
        self._last_media: float | None = None
        self.connects = 0
        self.gap_frames = 0
        self.stream_sid = ""

    @property
    def info(self) -> CallInfo:
        return self._info

    @property
    def ended(self) -> bool:
        return self._ended

    # --- socket side (called by the worker's WebSocket handler) ---------------------
    async def attach(self, ws: WireSocket) -> None:
        if self._ended:
            raise RuntimeError("call already ended")
        self._ws = ws
        self.connects += 1
        if self.connects > 1:
            self._await_start = True
            self._events.put(ConnectionRestored())
            log_event(self._log, "socket_restored", call_id=self._info.call_id, connects=self.connects)
        if self._ticker is None:
            self._ticker = asyncio.create_task(self._tick())
        await self._pump()

    def on_socket_closed(self, ws: WireSocket) -> None:
        if ws is not self._ws:
            return
        self._ws = None
        if not (self._stopped or self._ended):
            self._echoes_lost = True
            self._events.put(ConnectionLost())  # close without stop = lost connection
            log_event(self._log, "socket_lost", call_id=self._info.call_id)

    def on_text(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if msg.get("type") == "command_result":
            fut = self._waiters.pop(str(msg.get("id")), None)
            if fut is not None and not fut.done():
                fut.set_result(msg.get("ok") is not False)
            return
        event = msg.get("event")
        body = msg.get(str(event))
        body = body if isinstance(body, dict) else {}
        if event == "media":
            self._on_media(body.get("payload"))
        elif event == "mark":
            self._on_mark(str(body.get("name", "")))
        elif event == "dtmf" and body.get("digit"):
            self._events.put(Dtmf(str(body["digit"])))
        elif event == "start":
            self.stream_sid = str(msg.get("streamSid", ""))
            if self._await_start:
                self._await_start = False
                self._start_task = asyncio.create_task(self._on_restart())
        elif event == "stop":
            self._stopped = True
            self._end(EndReason.TRANSFERRED if self._transferring else EndReason.HANGUP)

    def _on_media(self, payload: Any) -> None:
        if not isinstance(payload, str) or self._ended:
            return
        try:
            pcm = mulaw_decode(base64.b64decode(payload, validate=True))
        except (ValueError, binascii.Error):
            return
        now = self._clock.now()
        if self._last_media is not None:
            missing = round((now - self._last_media) / 0.02) - 1
            if missing >= GAP_FILL_MIN_FRAMES:
                n = min(missing, GAP_FILL_MAX_FRAMES)
                self.gap_frames += n
                for _ in range(n):
                    self._events.put(AudioIn(b"\x00" * self._fb, now))
        self._last_media = now
        self._in += pcm
        while len(self._in) >= self._fb:
            self._events.put(AudioIn(bytes(self._in[: self._fb]), now))
            del self._in[: self._fb]

    def _on_mark(self, name: str) -> None:
        if self._fence is not None:
            if name == self._fence:
                self._fence = None
            return  # an echo after clear does not prove the audio was heard
        m = self._marks.pop(name, None)
        if m is None:
            return
        uid, pos_ms, offset = m
        self._anchor = (offset, self._clock.now())
        u = self._utts.get(uid)
        if u is None:
            return
        if pos_ms > u.reported:
            u.reported = pos_ms
            self._events.put(Played(uid, pos_ms))
        if u.end_marked and pos_ms >= pcm_ms(u.sent, self._rate):
            self._utts.pop(uid, None)

    # --- CallAudio -----------------------------------------------------------------------
    async def events(self) -> AsyncIterator[CallEvent]:
        while True:
            ev = cast(CallEvent, await self._events.get())
            yield ev
            if isinstance(ev, CallEnded):
                return

    async def play(self, utterance_id: str, pcm: bytes) -> None:
        if self._ended or not pcm:
            return
        u = self._utt(utterance_id)
        if not u.finished:
            u.queued += pcm
            await self._pump()

    async def finish(self, utterance_id: str) -> None:
        if self._ended:
            return
        u = self._utt(utterance_id)
        u.finished = True
        if u.sent == 0 and not u.queued:
            self._utts.pop(utterance_id, None)
            self._order.remove(utterance_id)
            self._events.put(Played(utterance_id, 0))
            return
        u.queued += b"\x00" * (-(u.sent + len(u.queued)) % self._fb)  # a sub-frame remnant never plays
        await self._pump()

    async def clear(self) -> Sequence[Played]:
        if self._ended:
            return []
        async with self._lock:
            now = self._clock.now()
            played = self._played_offset(now)
            out: list[Played] = []
            for uid, u in self._utts.items():
                sent_ms = pcm_ms(u.sent, self._rate)
                if u.end_marked and u.reported >= sent_ms:
                    continue
                heard = 0 if u.start is None else pcm_ms(max(0, played - u.start), self._rate)
                out.append(Played(uid, max(u.reported, min(heard, sent_ms))))
            self._utts.clear()
            self._order.clear()
            self._marks.clear()
            self._stream, self._anchor = 0, (0, now)
            self._echoes_lost = False
            if self._ws is not None and not self._await_start:
                await self._send_clear()
            else:
                self._fence = None  # the next "start" clears and fences on the new socket
            gone = {p.utterance_id for p in out}
            self._events.discard(lambda e: isinstance(e, Played) and e.utterance_id in gone)
            return out

    # --- CallControl ---------------------------------------------------------------------
    async def transfer(self, destination: str) -> None:
        self._transferring = True
        if not await self._command({"type": "command", "action": "transfer", "to": destination}):
            self._transferring = False
            raise RuntimeError("transfer refused")

    async def hangup(self) -> None:
        await self._command({"type": "command", "action": "hangup"})

    async def _command(self, body: dict[str, Any]) -> bool:
        """True when the module answers ok:true or the call stops. False for ok:false, no socket, a send error or no answer in 2 s."""
        if self._ended or self._ws is None:
            log_event(self._log, "command_not_sent", call_id=self._info.call_id, action=body["action"])
            return False
        self._cmds += 1
        cid = f"c{self._cmds}"
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._waiters[cid] = fut
        try:
            await self._ws.send(json.dumps({**body, "id": cid}))
            return bool(await with_timeout(self._clock, fut, COMMAND_TIMEOUT_S))
        except TimeoutError:
            log_event(self._log, "command_timeout", call_id=self._info.call_id, action=body["action"])
        except Exception as e:
            log_event(self._log, "command_failed", call_id=self._info.call_id, error=repr(e))
        finally:
            self._waiters.pop(cid, None)
        return False

    async def close(self) -> None:
        """Worker is done with this call. Closing the socket makes the module reconnect and give up."""
        self._end(EndReason.LOST)
        for t in (self._ticker, self._fence_timer, self._start_task):
            if t is not None:
                t.cancel()
        ws, self._ws = self._ws, None
        if ws is not None and not self._stopped:
            try:
                await ws.close()
            except Exception:
                pass

    # --- internals -------------------------------------------------------------------------
    def _end(self, reason: EndReason) -> None:
        if self._ended:
            return
        self._ended = True
        for fut in self._waiters.values():
            if not fut.done():
                fut.set_result(True)  # stop counts as success for a pending command
        self._events.put(CallEnded(reason))

    def _utt(self, uid: str) -> _Utt:
        u = self._utts.get(uid)
        if u is None:
            u = self._utts[uid] = _Utt(uid)
            self._order.append(uid)
        return u

    def _played_offset(self, now: float) -> int:
        """Last echoed mark + time since that echo, capped at the next mark not yet echoed."""
        offset, at = self._anchor
        est = offset + ms_bytes(int((now - at) * 1000), self._rate)
        cap = next(iter(self._marks.values()))[2] if self._marks and not self._echoes_lost else self._stream
        return max(offset, min(est, cap, self._stream))

    async def _on_restart(self) -> None:
        """Every reconnect: FreeSWITCH may still hold audio from before the loss, so clear and fence again."""
        async with self._lock:
            await self._send_clear()
        await self._pump()

    async def _send_clear(self) -> None:
        ws = self._ws
        if ws is None:
            return
        self._fences += 1
        fence = f"clear-{self._fences}"
        self._fence = fence
        try:
            await ws.send(json.dumps({"event": "clear"}))
            await ws.send(json.dumps({"event": "mark", "mark": {"name": fence}}))
        except Exception as e:
            log_event(self._log, "send_failed", call_id=self._info.call_id, error=repr(e))
        if self._fence_timer is not None:
            self._fence_timer.cancel()
        self._fence_timer = asyncio.create_task(self._fence_timeout(fence))

    async def _fence_timeout(self, fence: str) -> None:
        await self._clock.sleep(FENCE_TIMEOUT_S)
        if self._fence == fence:
            self._fence = None
            log_event(self._log, "fence_timeout", call_id=self._info.call_id, fence=fence)

    async def _tick(self) -> None:
        while not self._ended:
            await self._clock.sleep(0.02)
            await self._pump()

    async def _pump(self) -> None:
        if self._ended or self._ws is None or self._await_start:
            return
        async with self._lock:
            try:
                await self._pump_locked()
            except Exception as e:  # socket died mid-send: the session resumes from heard on restore
                log_event(self._log, "send_failed", call_id=self._info.call_id, error=repr(e))

    async def _pump_locked(self) -> None:
        ahead = ms_bytes(SEND_AHEAD_MS, self._rate)
        while self._order and (ws := self._ws) is not None:
            u = self._utts.get(self._order[0])
            if u is None:
                self._order.pop(0)
                continue
            to_mark = ms_bytes(u.next_mark_ms, self._rate) - u.sent
            if len(u.queued) >= to_mark:
                n, final = to_mark, False
            elif u.finished:
                n, final = len(u.queued), True
            else:
                return  # wait for more audio of this utterance
            now = self._clock.now()
            played = self._played_offset(now)
            if self._stream + n - played > ahead:
                return  # the estimate lags real playout, so this bound is safe
            if played >= self._stream:
                self._anchor = (self._stream, now)  # FreeSWITCH was idle: this audio starts now
            if u.start is None:
                u.start = self._stream
            chunk = bytes(u.queued[:n])
            del u.queued[:n]
            if chunk:
                payload = base64.b64encode(mulaw_encode(chunk)).decode()
                await ws.send(json.dumps({"event": "media", "media": {"payload": payload}}))
                u.sent += n
                self._stream += n
            u.seq += 1
            name = f"{u.uid}-{u.seq}"
            self._marks[name] = (u.uid, pcm_ms(u.sent, self._rate), self._stream)
            await ws.send(json.dumps({"event": "mark", "mark": {"name": name}}))
            if final:
                u.end_marked = True
                self._order.pop(0)
            else:
                u.next_mark_ms += MARK_EVERY_MS
