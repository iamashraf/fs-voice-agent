"""ESL framing: headers, bodies, limits, and refusal of unsafe commands."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from fsva.placement.esl import MAX_BODY, MAX_LINE, EslClosed, EslConnection, EslError, read_message


def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader(limit=MAX_LINE * 2)
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


class _Writer:
    def __init__(self) -> None:
        self.sent = b""

    def write(self, data: bytes) -> None:
        self.sent += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


def _conn(data: bytes = b"") -> tuple[EslConnection, _Writer]:
    w = _Writer()
    return EslConnection(_reader(data), cast(asyncio.StreamWriter, w)), w


async def test_reads_headers_and_decodes_values() -> None:
    m = await read_message(
        _reader(b"Content-Type: command/reply\nUnique-ID: abc-1\nvariable_fsva_agent: sup%20port\n\n")
    )
    assert m.headers["Unique-ID"] == "abc-1" and m.headers["variable_fsva_agent"] == "sup port"
    assert m.body == ""


async def test_reads_a_body_of_content_length_bytes() -> None:
    m = await read_message(_reader(b"Content-Type: api/response\nContent-Length: 6\n\n+OK ok\nnext: x\n\n"))
    assert m.body == "+OK ok" and m.kind == "api/response"


async def test_a_decoded_newline_stays_inside_one_value() -> None:
    m = await read_message(_reader(b"Unique-ID: abc%0Aapi%20hangup\n\n"))
    assert m.headers["Unique-ID"] == "abc\napi hangup"  # the placer rejects it by regex


async def test_line_too_long_is_refused() -> None:
    with pytest.raises(EslError):
        await read_message(_reader(b"X: " + b"a" * (MAX_LINE * 2) + b"\n\n"))


async def test_body_too_large_is_refused() -> None:
    with pytest.raises(EslError):
        await read_message(_reader(f"Content-Length: {MAX_BODY + 1}\n\n".encode()))


async def test_bad_header_and_bad_length_are_refused() -> None:
    with pytest.raises(EslError):
        await read_message(_reader(b"no colon here\n\n"))
    with pytest.raises(EslError):
        await read_message(_reader(b"Content-Length: abc\n\n"))


async def test_a_cut_body_or_eof_means_closed() -> None:
    with pytest.raises(EslClosed):
        await read_message(_reader(b"Content-Length: 10\n\nshort"))
    with pytest.raises(EslClosed):
        await read_message(_reader(b""))


async def test_silent_peer_times_out() -> None:
    with pytest.raises(TimeoutError):
        await read_message(_reader(b"", eof=False), timeout_s=0.05)


async def test_commands_with_cr_lf_or_nul_are_never_written() -> None:
    conn, w = _conn()
    for bad in ("uuid_kill x\nhangup", "a\rb", "a\0b"):
        with pytest.raises(EslError):
            await conn.api(bad)
    with pytest.raises(EslError):
        await conn.command("linger\nexit")
    with pytest.raises(EslError):
        await conn.execute("park\nexecute-app-arg: x")
    assert w.sent == b""


async def test_api_returns_the_body_and_execute_sends_sendmsg_without_a_uuid() -> None:
    conn, w = _conn(
        b"Content-Type: api/response\nContent-Length: 4\n\ntrue"
        b"Content-Type: command/reply\nReply-Text: +OK\n\n"
    )
    assert await conn.api("uuid_exists u1") == "true"
    assert await conn.execute("park") == "+OK"
    assert w.sent == b"api uuid_exists u1\n\nsendmsg\ncall-command: execute\nexecute-app-name: park\n\n"


async def test_events_before_a_reply_are_skipped() -> None:
    ev = b"Event-Name: CHANNEL_EXECUTE\n"
    conn, _ = _conn(
        b"Content-Type: text/event-plain\nContent-Length: %d\n\n" % len(ev)
        + ev
        + b"Content-Type: command/reply\nReply-Text: +OK Events Enabled\n\n"
    )
    assert await conn.myevents() == "+OK Events Enabled"


async def test_wait_hangup_returns_on_hangup_event_disconnect_or_eof() -> None:
    ev = b"Event-Name: CHANNEL_HANGUP\nUnique-ID: u1\n"
    for data in (
        b"Content-Type: text/event-plain\nContent-Length: %d\n\n" % len(ev) + ev,
        b"Content-Type: text/disconnect-notice\n\n",
        b"",
    ):
        conn, _ = _conn(data)
        await asyncio.wait_for(conn.wait_hangup(5), 1)
