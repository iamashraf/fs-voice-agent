"""A small stand-in for mod_earshot's twilio mode, for contract tests (no FreeSWITCH).

Copies what mod_earshot.c does at commit d1f2748:
- a mark is queued at play_in and echoed on the 20 ms write tick once play_out reaches it;
  a remnant shorter than one frame counts as drained for marks but stays in the buffer;
- clear zeroes the buffer and sets play_out = play_in, so pending marks echo on the next tick;
- at most 64 pending marks, extras dropped; play buffer capped at 2 MB;
- while the socket is down the buffer keeps playing and marks that come due are lost.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections import deque

from fsva.audio import frame_bytes, mulaw_decode, mulaw_encode, pcm_ms
from fsva.clock import Clock
from fsva.transport.earshot import EarshotCall

MARKS_MAX = 64
PLAY_BUF_MAX = 2 * 1024 * 1024


class _SimSocket:
    def __init__(self, sim: EarshotSim):
        self.sim = sim
        self.open = True

    async def send(self, text: str) -> None:
        if self.open:
            asyncio.get_running_loop().call_soon(self.sim.from_worker, self, text)

    async def close(self) -> None:
        if self.open:
            self.open = False
            asyncio.get_running_loop().call_soon(self.sim.call.on_socket_closed, self)


class EarshotSim:
    def __init__(self, clock: Clock, call: EarshotCall, rate: int = 8000):
        self._clock = clock
        self.call = call
        self._rate = rate
        self._fb = frame_bytes(rate)
        self.play_buf = bytearray()
        self.play_in = 0
        self.play_out = 0
        self.marks: deque[tuple[str, int]] = deque()
        self.max_pending_marks = 0
        self.dropped_marks = 0
        self.marks_seen: list[str] = []
        self.mark_positions_ms: list[int] = []
        self.marks_echoed_after_clear = 0
        self.frames: list[bytes] = []
        self.commands: list[str] = []
        self.clears = 0
        self.caller = bytearray()
        self.lose_fence = False
        self.respond_commands = True
        self.command_ok = True  # False: answer every command with ok:false and do nothing
        self.hangup_with_stop = True
        self._after_clear = False
        self._sock: _SimSocket | None = None
        self._ticker: asyncio.Task[None] | None = None
        self._stopped = False

    async def connect(self) -> None:
        if self._sock is not None:
            self._sock.open = False
        sock = self._sock = _SimSocket(self)
        await self.call.attach(sock)
        self._send({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        params = {"earshot_channel_uuid": self.call.info.call_id}
        self._send({"event": "start", "streamSid": "MZsim", "start": {"customParameters": params}})
        if self._ticker is None:
            self._ticker = asyncio.create_task(self._tick())

    def drop(self) -> None:
        """The socket goes away without stop."""
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.open = False
            asyncio.get_running_loop().call_soon(self.call.on_socket_closed, sock)

    def hangup(self) -> None:
        sock = self._sock
        if sock is not None:
            if self.hangup_with_stop:
                self._send({"event": "stop"})
            self._sock = None
            sock.open = False
            asyncio.get_running_loop().call_soon(self.call.on_socket_closed, sock)
        self.stop()

    def stop(self) -> None:
        self._stopped = True
        if self._ticker is not None:
            self._ticker.cancel()

    def say(self, pcm: bytes) -> None:
        self.caller += pcm

    def buffered_ms(self) -> int:
        return pcm_ms(len(self.play_buf), self._rate)

    def _send(self, obj: object) -> None:
        if self._sock is not None:
            asyncio.get_running_loop().call_soon(self.call.on_text, json.dumps(obj))

    def from_worker(self, sock: _SimSocket, text: str) -> None:
        if sock is not self._sock or not sock.open:
            return  # messages for an old connection are dropped
        msg = json.loads(text)
        if msg.get("type") == "command":
            self.commands.append(text)
            if self.respond_commands:
                self._send({"type": "command_result", "id": msg.get("id"), "ok": self.command_ok})
                if self.command_ok and msg.get("action") in ("transfer", "hangup"):
                    self.hangup()  # the handoff extension runs earshot stop
            return
        event = msg.get("event")
        if event == "media":
            pcm = mulaw_decode(base64.b64decode(msg["media"]["payload"]))
            if len(self.play_buf) < PLAY_BUF_MAX:
                self.play_buf += pcm
                self.play_in += len(pcm)
        elif event == "mark":
            self._on_mark(msg["mark"]["name"])
        elif event == "clear":
            self.clears += 1
            self.play_buf.clear()
            self.play_out = self.play_in
            self._after_clear = True

    def _on_mark(self, name: str) -> None:
        self.marks_seen.append(name)
        self.mark_positions_ms.append(pcm_ms(self.play_in, self._rate))
        if self.lose_fence and name.startswith("clear-"):
            return
        if len(self.marks) >= MARKS_MAX:
            self.dropped_marks += 1
            return
        self.marks.append((name, self.play_in))
        self.max_pending_marks = max(self.max_pending_marks, len(self.marks))

    async def _tick(self) -> None:
        silence = b"\x00" * self._fb
        while not self._stopped:
            await self._clock.sleep(0.02)
            frame = bytes(self.caller[: self._fb]).ljust(self._fb, b"\x00")
            del self.caller[: self._fb]
            payload = base64.b64encode(mulaw_encode(frame)).decode()
            self._send({"event": "media", "streamSid": "MZsim", "media": {"payload": payload}})
            if len(self.play_buf) >= self._fb:
                self.frames.append(bytes(self.play_buf[: self._fb]))
                del self.play_buf[: self._fb]
                self.play_out += self._fb
            else:
                self.frames.append(silence)
            left = len(self.play_buf)
            drained = self.play_out + (left if left < self._fb else 0)
            while self.marks and self.marks[0][1] <= drained:
                name, _ = self.marks.popleft()
                if self._after_clear:
                    self.marks_echoed_after_clear += 1
                self._send({"event": "mark", "streamSid": "MZsim", "mark": {"name": name}})
            if not self.marks:
                self._after_clear = False
