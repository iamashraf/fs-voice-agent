"""Minimal FreeSWITCH Event Socket, outbound mode: FreeSWITCH connects to us, once per call.

Everything read from the peer is untrusted. Values are URL-decoded here, so a header can hold a
newline or a space: the callers validate before a value goes into a command, and send() refuses
any command that holds CR, LF or NUL.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import unquote

MAX_LINE = 8192
MAX_HEADERS = 2000  # a connect reply carries every channel variable
MAX_BODY = 262144
REPLY_TIMEOUT_S = 5.0
_HANGUP = re.compile(r"^Event-Name: CHANNEL_(?:HANGUP|DESTROY)\b", re.M)


class EslError(Exception):
    """The peer broke the protocol or a command was unsafe."""


class EslClosed(EslError):
    """The peer went away."""


@dataclass(frozen=True)
class Message:
    headers: dict[str, str]
    body: str = ""

    @property
    def kind(self) -> str:
        return self.headers.get("Content-Type", "")


async def _line(reader: asyncio.StreamReader) -> str:
    try:
        raw = await reader.readuntil(b"\n")
    except asyncio.IncompleteReadError as e:
        raise EslClosed("connection closed") from e
    except (asyncio.LimitOverrunError, ValueError) as e:
        raise EslError("line too long") from e
    if len(raw) > MAX_LINE:
        raise EslError("line too long")
    return raw.decode("utf-8", "replace").rstrip("\r\n")


async def read_message(reader: asyncio.StreamReader, timeout_s: float = REPLY_TIMEOUT_S) -> Message:
    """One message: header lines, a blank line, then Content-Length bytes of body."""
    async with asyncio.timeout(timeout_s):
        headers: dict[str, str] = {}
        while True:
            line = await _line(reader)
            if not line:
                if headers:
                    break
                continue  # stray blank line between messages
            name, sep, value = line.partition(":")
            if not sep or len(headers) >= MAX_HEADERS:
                raise EslError("bad header")
            headers[name.strip()] = unquote(value.strip())
        try:
            n = int(headers.get("Content-Length", "0"))
        except ValueError as e:
            raise EslError("bad Content-Length") from e
        if not 0 <= n <= MAX_BODY:
            raise EslError("body too large")
        try:
            body = await reader.readexactly(n) if n else b""
        except asyncio.IncompleteReadError as e:
            raise EslClosed("connection closed in a body") from e
        return Message(headers, body.decode("utf-8", "replace"))


class EslConnection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._r = reader
        self._w = writer

    async def _send(self, text: str) -> None:
        if "\0" in text:
            raise EslError("NUL in command")
        self._w.write(text.encode())
        try:
            await self._w.drain()
        except ConnectionError as e:
            raise EslClosed("connection closed") from e

    async def _reply(self) -> Message:
        """The next reply; events that arrive first (after myevents) are skipped."""
        while True:
            m = await read_message(self._r)
            if m.kind == "text/disconnect-notice":
                raise EslClosed("disconnect notice")
            if not m.kind.startswith("text/event"):
                return m

    async def command(self, line: str) -> str:
        """One line command; returns Reply-Text."""
        if "\r" in line or "\n" in line:
            raise EslError("CR or LF in command")
        await self._send(line + "\n\n")
        return (await self._reply()).headers.get("Reply-Text", "")

    async def connect(self) -> dict[str, str]:
        """Channel data of the call: Unique-ID, Channel-Variable-* or variable_*."""
        await self._send("connect\n\n")
        return (await self._reply()).headers

    async def api(self, cmd: str) -> str:
        if "\r" in cmd or "\n" in cmd:
            raise EslError("CR or LF in command")
        await self._send(f"api {cmd}\n\n")
        m = await self._reply()
        return (m.body or m.headers.get("Reply-Text", "")).rstrip()

    async def execute(self, app: str) -> str:
        """Run a dialplan app on this call (outbound mode names the channel itself)."""
        if not re.fullmatch(r"[a-z_]+", app):
            raise EslError("bad app name")
        await self._send(f"sendmsg\ncall-command: execute\nexecute-app-name: {app}\n\n")
        return (await self._reply()).headers.get("Reply-Text", "")

    async def linger(self) -> str:
        return await self.command("linger")

    async def myevents(self) -> str:
        return await self.command("myevents")

    async def wait_hangup(self, timeout_s: float) -> None:
        """Return when the call hangs up or the peer disconnects. Use after myevents and linger."""
        try:
            async with asyncio.timeout(timeout_s):
                while True:
                    m = await read_message(self._r, timeout_s)
                    if m.kind == "text/disconnect-notice" or _HANGUP.search(m.body):
                        return
        except EslClosed:
            return

    def close(self) -> None:
        self._w.close()


class EslChannel:
    """The call as the placer sees it. fallback() only marks: the dialplan transfers once we close."""

    def __init__(self, conn: EslConnection, uuid: str, agent: str):
        self._c = conn
        self.uuid = uuid
        self.agent = agent
        self.wants_fallback = False

    async def api(self, cmd: str) -> str:
        return await self._c.api(cmd)

    async def getvar(self, name: str) -> str:
        v = await self._c.api(f"uuid_getvar {self.uuid} {name}")
        return "" if v == "_undef_" or v.startswith("-ERR") else v

    async def clear_esl_key(self) -> bool:
        """Remove the placement key from the channel (no value). False: FreeSWITCH did not say +OK."""
        return (await self._c.api(f"uuid_setvar {self.uuid} fsva_esl_key")).startswith("+OK")

    async def setvar(self, name: str, value: str) -> None:
        await self._c.api(f"uuid_setvar {self.uuid} {name} {value}")

    async def park(self) -> None:
        await self._c.execute("park")

    async def fallback(self) -> None:
        self.wants_fallback = True

    async def alive(self) -> bool:
        return await self._c.api(f"uuid_exists {self.uuid}") == "true"
