"""EslServer over a real localhost socket, with a small fake FreeSWITCH as the client."""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from urllib.parse import quote

import pytest

from fsva.placement.placer import Granted
from fsva.placement.serve import EslServer
from fsva.reasons import Reason

KEY = "k3y-for-tests"


def _api(body: str) -> bytes:
    return f"Content-Type: api/response\nContent-Length: {len(body)}\n\n{body}".encode()


def _reply(text: str = "+OK") -> bytes:
    return f"Content-Type: command/reply\nReply-Text: {text}\n\n".encode()


@dataclass
class FakeFs:
    """Answers the commands the server sends. `connected`: what status says."""

    uuid: str = "call-1"
    agent: str = "support"
    key: str | None = KEY  # None: the channel variable is not set at all
    key_header: str = "variable_fsva_esl_key"
    connected: bool = True
    got: list[str] = field(default_factory=list)
    closed_by_server: bool = False

    def answer(self, cmd: str) -> bytes:
        if cmd.startswith("api uuid_exists"):
            return _api("true")
        if cmd.startswith("api uuid_getvar"):
            return _api("_undef_")
        if cmd.endswith(" status"):
            return _api('{"ws_connected":1}' if self.connected else '{"ws_connected":0}')
        if cmd.startswith("api earshot") and " start " in cmd:
            return _api("+OK Success")
        if cmd.startswith("api"):
            return _api("+OK")
        return _reply()

    async def run(self, port: int, hangup_after_park: bool = True) -> None:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        first = await asyncio.wait_for(r.readuntil(b"\n\n"), 2)
        assert first == b"connect\n\n"
        chan = f"Content-Type: command/reply\nReply-Text: +OK\nUnique-ID: {quote(self.uuid)}\n"
        key = "" if self.key is None else f"{self.key_header}: {quote(self.key)}\n"
        w.write(f"{chan}variable_fsva_agent: {quote(self.agent)}\n{key}\n".encode())
        try:
            while True:
                cmd = (await asyncio.wait_for(r.readuntil(b"\n\n"), 5)).decode().strip()
                self.got.append(cmd)
                w.write(self.answer(cmd))
                if cmd.startswith("linger") and hangup_after_park:
                    ev = b"Event-Name: CHANNEL_HANGUP\n"
                    w.write(b"Content-Type: text/event-plain\nContent-Length: %d\n\n" % len(ev) + ev)
        except asyncio.IncompleteReadError:
            self.closed_by_server = True
        finally:
            w.close()


async def _busy(call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
    return "no_worker"


async def _grant(call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
    return Granted("w1", "ws://w1/earshot", "tok")


@pytest.fixture
async def serve() -> AsyncIterator[tuple[EslServer, int]]:
    s = EslServer(_grant, "127.0.0.1", 0, KEY, hold_s=5)
    port = await s.start()
    yield s, port
    await s.close()


async def test_happy_call_is_placed_parked_and_closed_on_hangup(serve: tuple[EslServer, int]) -> None:
    _, port = serve
    fs = FakeFs()
    await asyncio.wait_for(fs.run(port), 5)
    assert fs.closed_by_server
    assert "api earshot call-1 start ws://w1/earshot proto=twilio dtmf=on vad=on" in "\n".join(fs.got)
    assert "api uuid_setvar call-1 EARSHOT_AUTH Bearer tok" in fs.got
    park = "sendmsg\ncall-command: execute\nexecute-app-name: park"
    assert fs.got.index(park) < fs.got.index("myevents") < fs.got.index("linger")


CLEAR = "api uuid_setvar call-1 fsva_esl_key"


async def test_the_key_is_cleared_from_the_channel_before_any_worker_command(
    serve: tuple[EslServer, int],
) -> None:
    _, port = serve
    fs = FakeFs()
    await asyncio.wait_for(fs.run(port), 5)
    assert fs.got[0] == CLEAR  # exact: no value, so the variable is removed
    worker = [i for i, c in enumerate(fs.got) if "earshot" in c or "fsva_state" in c]
    assert worker and fs.got.index(CLEAR) < min(worker)


async def test_a_failed_clear_falls_back_and_starts_no_worker(serve: tuple[EslServer, int]) -> None:
    class ClearFails(FakeFs):
        def answer(self, cmd: str) -> bytes:
            return _api("-ERR No such channel!") if cmd == CLEAR else super().answer(cmd)

    _, port = serve
    fs = ClearFails()
    await asyncio.wait_for(fs.run(port), 5)
    assert fs.closed_by_server and fs.got == [CLEAR]


async def test_busy_dispatcher_closes_the_socket_so_the_dialplan_falls_back() -> None:
    s = EslServer(_busy, "127.0.0.1", 0, KEY)
    port = await s.start()
    fs = FakeFs()
    await asyncio.wait_for(fs.run(port), 5)
    await s.close()
    assert fs.closed_by_server
    assert fs.got == [CLEAR, "api uuid_setvar call-1 fsva_state placing"]


async def test_workers_that_never_connect_end_with_stop_and_a_closed_socket(
    serve: tuple[EslServer, int],
) -> None:
    _, port = serve
    fs = FakeFs(connected=False)
    await asyncio.wait_for(fs.run(port), 10)
    assert fs.closed_by_server and fs.got.count("api earshot call-1 stop") == 2
    assert not any(c.startswith("sendmsg") for c in fs.got)


@pytest.mark.parametrize("uuid", ["x\napi hangup", "x y", "x%0A", ""])
async def test_a_hostile_unique_id_gets_no_command_at_all(serve: tuple[EslServer, int], uuid: str) -> None:
    _, port = serve
    fs = FakeFs(uuid=uuid)
    await asyncio.wait_for(fs.run(port), 5)
    assert fs.closed_by_server and fs.got == []


async def test_a_hostile_agent_name_gets_no_command(serve: tuple[EslServer, int]) -> None:
    _, port = serve
    fs = FakeFs(agent="support\napi hangup")
    await asyncio.wait_for(fs.run(port), 5)
    assert fs.got == []


async def test_a_peer_that_sends_garbage_or_nothing_is_dropped(serve: tuple[EslServer, int]) -> None:
    _, port = serve
    r, w = await asyncio.open_connection("127.0.0.1", port)
    await r.readuntil(b"\n\n")
    w.write(b"X: " + b"a" * 40000 + b"\n\n")
    assert await asyncio.wait_for(r.read(), 5) == b""  # the server closed
    w.close()


async def test_connections_over_the_limit_are_closed_at_once() -> None:
    s = EslServer(_grant, "127.0.0.1", 0, KEY, limit=1)
    port = await s.start()
    r1, w1 = await asyncio.open_connection("127.0.0.1", port)
    await r1.readuntil(b"\n\n")  # first holds the only slot, waiting for our connect reply
    r2, w2 = await asyncio.open_connection("127.0.0.1", port)
    assert await asyncio.wait_for(r2.read(), 2) == b""
    for w in (w1, w2):
        w.close()
    await s.close()


async def _reserve_must_not_run(call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
    raise AssertionError("a worker was reserved for an unauthenticated peer")


@pytest.mark.parametrize(
    "fs",
    [
        FakeFs(key="wrong-key"),
        FakeFs(key=""),
        FakeFs(key=None),
        FakeFs(key=KEY, key_header="Channel-Variable-fsva_esl_key"),  # only the verified header name counts
        FakeFs(key=KEY[:-1]),
        FakeFs(key=KEY + "x"),
    ],
    ids=["wrong", "empty", "missing", "other-header-name", "prefix", "suffix"],
)
async def test_a_wrong_or_missing_key_gets_nothing_and_reserves_no_worker(
    fs: FakeFs, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    s = EslServer(_reserve_must_not_run, "127.0.0.1", 0, KEY)
    port = await s.start()
    await asyncio.wait_for(fs.run(port), 5)
    await s.close()
    assert fs.closed_by_server and fs.got == []  # no setvar, no earshot start, no worker URL or token
    lines = [r.getMessage() for r in caplog.records if '"reason"' in r.getMessage()]
    assert len(lines) == 1 and f'"reason":"{Reason.ESL_KEY_REJECTED.value}"' in lines[0]
    assert KEY not in caplog.text and (fs.key or "\0") not in caplog.text


async def test_the_key_is_compared_with_hmac_compare_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        seen.append((a, b))
        return bool(real(a, b))

    monkeypatch.setattr(hmac, "compare_digest", spy)
    s = EslServer(_grant, "127.0.0.1", 0, KEY, hold_s=5)
    port = await s.start()
    await asyncio.wait_for(FakeFs().run(port), 5)
    await s.close()
    assert seen == [(KEY.encode(), KEY.encode())]


def test_a_server_without_a_key_refuses_to_exist() -> None:
    for bad in ("", " "):
        with pytest.raises(ValueError, match="FSVA_ESL_KEY"):
            EslServer(_grant, "127.0.0.1", 0, bad)


async def test_the_agent_name_is_read_from_the_variable_header_only() -> None:
    got: list[str] = []

    async def reserve(call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
        got.append(agent)
        return "no_worker"

    s = EslServer(reserve, "127.0.0.1", 0, KEY)
    port = await s.start()
    await asyncio.wait_for(FakeFs(agent="billing").run(port), 5)
    await s.close()
    assert got == ["billing"]
