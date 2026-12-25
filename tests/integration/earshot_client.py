"""A minimal mod_earshot stand-in (twilio proto) over a real WebSocket, in real time."""

from __future__ import annotations

import asyncio
import base64
import json
from collections import deque

import aiohttp

from fsva.audio import mulaw_decode, mulaw_encode

FRAME = 320


class EarshotClient:
    def __init__(self, url: str, uuid: str, token: str):
        self.url, self.uuid, self.token = url, uuid, token
        self.play_buf = bytearray()
        self.play_in = 0
        self.play_out = 0
        self.marks: deque[tuple[str, int]] = deque()
        self.echoed = 0
        self.commands: list[dict[str, object]] = []
        self.status: int | None = None
        self.caller = bytearray()
        self.heard = bytearray()  # agent audio as the caller heard it
        self._http: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def played_ms(self) -> int:
        return self.play_out // 16

    async def connect(self) -> bool:
        self._http = aiohttp.ClientSession()
        headers = {"Authorization": f"Bearer {self.token}", "X-Channel-UUID": self.uuid}
        try:
            self._ws = await self._http.ws_connect(self.url, headers=headers)
        except aiohttp.WSServerHandshakeError as e:
            self.status = e.status
            await self._http.close()
            return False
        await self._send({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        await self._send({"event": "start", "streamSid": "MZtest", "start": {"customParameters": {}}})
        self._tasks = [asyncio.create_task(self._reader()), asyncio.create_task(self._ticker())]
        return True

    async def _send(self, obj: object) -> None:
        if self._ws is not None and not self._ws.closed:
            await self._ws.send_str(json.dumps(obj))

    async def _reader(self) -> None:
        assert self._ws is not None
        async for msg in self._ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                break
            data = json.loads(msg.data)
            if data.get("type") == "command":
                self.commands.append(data)
                await self._send({"type": "command_result", "id": data.get("id"), "ok": True})
            elif data.get("event") == "media":
                pcm = mulaw_decode(base64.b64decode(data["media"]["payload"]))
                self.play_buf += pcm
                self.play_in += len(pcm)
            elif data.get("event") == "mark":
                self.marks.append((data["mark"]["name"], self.play_in))
            elif data.get("event") == "clear":
                self.play_buf.clear()
                self.play_out = self.play_in

    async def _ticker(self) -> None:
        silence = base64.b64encode(mulaw_encode(b"\x00" * FRAME)).decode()
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while True:
            next_at += 0.02
            await asyncio.sleep(max(0.0, next_at - loop.time()))
            payload = silence
            if self.caller:
                frame = bytes(self.caller[:FRAME]).ljust(FRAME, b"\x00")
                del self.caller[:FRAME]
                payload = base64.b64encode(mulaw_encode(frame)).decode()
            await self._send({"event": "media", "streamSid": "MZtest", "media": {"payload": payload}})
            if len(self.play_buf) >= FRAME:
                self.heard += self.play_buf[:FRAME]
                del self.play_buf[:FRAME]
                self.play_out += FRAME
            else:
                self.heard += b"\x00" * FRAME
            left = len(self.play_buf)
            drained = self.play_out + (left if left < FRAME else 0)
            while self.marks and self.marks[0][1] <= drained:
                name, _ = self.marks.popleft()
                self.echoed += 1
                await self._send({"event": "mark", "streamSid": "MZtest", "mark": {"name": name}})

    def say(self, pcm: bytes) -> None:
        self.caller += pcm

    async def stop(self) -> None:
        await self._send({"event": "stop"})
        await self.close()

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._ws is not None:
            await self._ws.close()
        if self._http is not None:
            await self._http.close()
