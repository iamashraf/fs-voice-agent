"""Extension points: each test adds a toy extension by name from inside the test and touches no core file."""

from __future__ import annotations

import copy
import importlib
import logging
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from fsva.agents.definition import Agent
from fsva.clock import FakeClock, settle
from fsva.providers.base import LanguageModel
from fsva.providers.fakes import FakeLlm, FakeStt, FakeTts
from fsva.replies.base import CallAction, ReplyEvent, ReplyRequest, TextDelta
from fsva.testing import speech_pcm
from fsva.transport.base import CallEvent, CallInfo, Played


def _isolated(monkeypatch: pytest.MonkeyPatch, *registries: Any) -> None:
    """Give each registry a private copy of its dict, so a toy name never outlives its test."""
    for reg in registries:
        monkeypatch.setattr(reg, "_items", dict(reg._items))


def test_registry_rules() -> None:
    from fsva.registry import Registry

    reg: Registry[int] = Registry("thing")
    reg.register("a", 1)
    assert reg.get("a") == 1 and reg.names() == ["a"]
    with pytest.raises(ValueError, match="'a'"):
        reg.register("a", 2)
    with pytest.raises(KeyError, match=r"thing 'b'.*a"):
        reg.get("b")


def test_plugin_module_registers_itself_on_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.agents import AGENTS, load_agent
    from fsva.registry import load_plugins

    _isolated(monkeypatch, AGENTS)
    (tmp_path / "toy_plugin_mod.py").write_text(
        "from fsva.agents import AGENTS\nfrom fsva.agents.definition import Agent\n"
        "AGENTS.register('plugged', lambda: Agent('plugged', 'i', 'g'))\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        load_plugins({"FSVA_PLUGINS": " toy_plugin_mod "})
        assert load_agent("plugged").name == "plugged"
    finally:
        sys.modules.pop("toy_plugin_mod", None)
        importlib.invalidate_caches()


def test_plugin_import_error_stops_startup_naming_the_module() -> None:
    from fsva.registry import load_plugins

    with pytest.raises(SystemExit, match="no_such_plugin_mod"):
        load_plugins({"FSVA_PLUGINS": "no_such_plugin_mod"})


def test_registered_agent_loads_by_name_and_unknown_lists_known(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.agents import AGENTS, load_agent

    _isolated(monkeypatch, AGENTS)
    toy = Agent("toy", "be a toy", "hello")
    AGENTS.register("toy", lambda: toy)
    assert load_agent("toy") is toy
    with pytest.raises(KeyError) as e:
        load_agent("nope")
    assert all(n in str(e.value) for n in ("nope", "support", "login_help", "toy"))


async def test_agent_names_a_registered_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.worker.factory import ENGINES, make_engine

    class ToyEngine:
        async def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]:
            yield TextDelta("toy")

    _isolated(monkeypatch, ENGINES)
    ENGINES.register("toy", lambda agent, llm, clock, call_id, logger: ToyEngine())
    clock = FakeClock()
    engine = make_engine(Agent("t", "i", "g", engine="toy"), FakeLlm(clock, []), clock, "c1")
    assert isinstance(engine, ToyEngine)
    assert (
        type(make_engine(Agent("t", "i", "g"), FakeLlm(clock, []), clock, "c1")).__name__
        == "PlainReplyEngine"
    )


async def test_env_selects_a_registered_stt_and_deadlines_still_wrap_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fsva.providers.deadline import DeadlineStt
    from fsva.worker.factory import LLM, STT, TTS, local_providers

    class ToyStt:
        async def push(self, pcm: bytes) -> None: ...

        async def transcribe(self) -> str:
            return "toy words"

        async def reset(self) -> None: ...

    _isolated(monkeypatch, STT, LLM, TTS)
    STT.register("toy", lambda env: ToyStt)
    LLM.register("toy", lambda env: lambda: _no_llm())
    TTS.register("toy", lambda env: FakeTts)
    env = {"FSVA_STT": "toy", "FSVA_LLM": "toy", "FSVA_TTS": "toy", "FSVA_VAD": "energy"}
    p = local_providers(env)
    stt = p.stt()
    assert isinstance(stt, DeadlineStt)
    assert await stt.transcribe() == "toy words"
    assert isinstance(p.tts().sample_rate, int)


def _no_llm() -> LanguageModel:
    return FakeLlm(FakeClock(), [])


@pytest.mark.parametrize("var", ["FSVA_STT", "FSVA_LLM", "FSVA_TTS", "FSVA_VAD"])
def test_unknown_provider_name_stops_startup_naming_the_variable(
    var: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fsva.worker.factory import LLM, STT, TTS, VAD, local_providers

    _isolated(monkeypatch, STT, LLM, TTS, VAD)
    regs: list[Any] = [STT, LLM, TTS, VAD]
    for reg in regs:  # the other three resolve to toys, so no model extra is needed
        reg.register("toy", lambda env: lambda: object())
    env = {"FSVA_STT": "toy", "FSVA_LLM": "toy", "FSVA_TTS": "toy", "FSVA_VAD": "toy", var: "nope"}
    with pytest.raises(SystemExit, match=f"{var}.*nope"):
        local_providers(env)


class _ToyCall:
    """A transport that is only a thin wrapper over the fake audio and control."""

    def __init__(self, info: CallInfo, clock: Any):
        from fsva.transport.fake import FakeCallAudio, FakeCallControl

        self.fake = FakeCallAudio(clock, info.call_id)
        self._control = FakeCallControl(self.fake, clock)
        self.gap_frames = 0
        self.closed = False

    @property
    def info(self) -> CallInfo:
        return self.fake.info

    def events(self) -> AsyncIterator[CallEvent]:
        return self.fake.events()

    async def play(self, utterance_id: str, pcm: bytes) -> None:
        await self.fake.play(utterance_id, pcm)

    async def finish(self, utterance_id: str) -> None:
        await self.fake.finish(utterance_id)

    async def clear(self) -> Sequence[Played]:
        return await self.fake.clear()

    async def transfer(self, destination: str) -> None:
        await self._control.transfer(destination)

    async def hangup(self) -> None:
        await self._control.hangup()

    @property
    def ended(self) -> bool:
        return self.fake._ended

    async def close(self) -> None:
        self.closed = True


class _ToyTransport:
    path = "/toy"
    hold_s = 5.0

    def __init__(self) -> None:
        self.calls: list[_ToyCall] = []

    def new_call(self, info: CallInfo, clock: Any) -> _ToyCall:
        self.calls.append(_ToyCall(info, clock))
        return self.calls[-1]

    def routes(self, app: Any, admit: Any, log: Any) -> None:
        app["toy_routes"] = True


async def test_env_selects_a_registered_transport_and_a_worker_call_runs_over_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fsva.turn.vad import EnergyVad
    from fsva.worker.factory import Providers
    from fsva.worker.transports import TRANSPORTS, select_transport
    from fsva.worker.worker import Worker, WorkerConfig

    toy = _ToyTransport()
    _isolated(monkeypatch, TRANSPORTS)
    TRANSPORTS.register("toy", lambda: toy)
    clock = FakeClock()
    providers = Providers(
        stt=lambda: FakeStt({0: "hello there"}),
        llm=lambda: FakeLlm(clock, ["Hi, how can I help?"] * 3),
        tts=FakeTts,
        vad=EnergyVad,
    )
    w = Worker(
        WorkerConfig(static_token="tok"),
        providers,
        clock=clock,
        transport=select_transport({"FSVA_TRANSPORT": "toy"}),
    )
    assert w.app()["toy_routes"] is True
    live = w.admit("u1", "tok")
    assert live is not None and toy.calls[0] is live.call
    await settle()
    toy.calls[0].fake.say(speech_pcm(0, 600))
    toy.calls[0].fake.say(b"\x00" * 16000)
    for _ in range(300):
        await clock.advance(0.1)
        if any(m.role == "user" for m in live.session.history) and any(
            m.role == "assistant" for m in live.session.history
        ):
            break
    assert [m.role for m in live.session.history if m.role == "user"] == ["user"]
    toy.calls[0].fake.hangup()
    await settle()


def test_unknown_transport_stops_startup_naming_the_variable() -> None:
    from fsva.worker.transports import select_transport

    with pytest.raises(SystemExit, match=r"FSVA_TRANSPORT.*nope"):
        select_transport({"FSVA_TRANSPORT": "nope"})
    assert type(select_transport({})).__name__ == "EarshotTransport"


def test_transfer_and_fallback_targets_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.agents import support

    assert support.agent.destination("person") == "fsva_to_support"
    assert Agent("a", "i", "g").fallback == "fsva_to_fallback"
    monkeypatch.setenv("FSVA_TRANSFER_TARGET", "ext_1000")
    monkeypatch.setenv("FSVA_FALLBACK_TARGET", "ext_9999")
    try:
        importlib.reload(support)
        assert support.agent.destination("person") == "ext_1000"
        assert support.agent.fallback == "ext_9999"
    finally:
        monkeypatch.undo()
        importlib.reload(support)
    assert support.agent.destination("person") == "fsva_to_support"


def _action_engine(kind: str) -> Any:
    class _Eng:
        async def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]:
            yield TextDelta("One moment. ")
            yield CallAction(kind, "x")

    return _Eng()


async def _action_rig(monkeypatch: pytest.MonkeyPatch, kind: str) -> Any:
    from fsva.testing import make_rig, test_agent
    from fsva.worker.factory import ENGINES

    _isolated(monkeypatch, ENGINES)
    ENGINES.register("toy_act", lambda agent, llm, clock, call_id, logger: _action_engine(kind))
    agent = copy.copy(test_agent())
    agent.engine = "toy_act"
    rig = await make_rig(texts={1: "hello"}, agent=agent)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(6.0)
    return rig


async def test_a_registered_call_action_runs_and_closes_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.replies.actions import ACTIONS, ActionSpec
    from fsva.transport.base import EndReason

    ran: list[str | None] = []

    async def run(control: Any, destination: str | None, agent: Agent) -> None:
        ran.append(destination)

    _isolated(monkeypatch, ACTIONS)
    ACTIONS.register("toy_hold", ActionSpec(run))
    rig = await _action_rig(monkeypatch, "toy_hold")
    assert ran == ["x"]
    assert rig.task.result() is EndReason.HANGUP


async def test_an_unregistered_call_action_is_logged_and_does_not_crash(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from fsva.transport.base import EndReason

    with caplog.at_level(logging.INFO):
        rig = await _action_rig(monkeypatch, "no_such_action")
    assert [r for r in caplog.records if getattr(r, "fsva_event", "") == "call_action_failed"]
    assert rig.control.hangups == 1  # fail closed: the call is never left open
    assert rig.task.result() is EndReason.HANGUP


async def test_a_failed_action_does_not_set_its_end_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.replies.actions import ACTIONS, ActionSpec
    from fsva.transport.base import EndReason

    async def run(control: Any, destination: str | None, agent: Agent) -> None:
        raise RuntimeError("refused")

    _isolated(monkeypatch, ACTIONS)
    ACTIONS.register("toy_fail", ActionSpec(run, end_reason="transferred"))
    rig = await _action_rig(monkeypatch, "toy_fail")
    assert rig.task.result() is EndReason.HANGUP


async def test_a_successful_transfer_ends_the_session_as_transferred(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.transport.base import EndReason
    from fsva.transport.fake import FakeCallControl

    async def quiet_transfer(self: FakeCallControl, destination: str) -> None:
        self.transfers.append(destination)  # unlike the fake, no end event: the session's own reason shows

    monkeypatch.setattr(FakeCallControl, "transfer", quiet_transfer)
    rig = await _action_rig(monkeypatch, "transfer")
    assert rig.control.transfers == [rig.session.agent.fallback]  # "x" is not a configured target
    assert rig.task.result() is EndReason.TRANSFERRED


async def test_a_toy_action_with_a_valid_end_reason_ends_the_session_with_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fsva.replies.actions import ACTIONS, ActionSpec
    from fsva.transport.base import EndReason

    async def run(control: Any, destination: str | None, agent: Agent) -> None: ...

    _isolated(monkeypatch, ACTIONS)
    ACTIONS.register("toy_end", ActionSpec(run, end_reason="error"))
    rig = await _action_rig(monkeypatch, "toy_end")
    assert rig.task.result() is EndReason.ERROR


@pytest.mark.parametrize("bad", ["Transferred", "", "bye", "TRANSFERRED"])
def test_registering_an_action_with_an_unknown_end_reason_is_refused(
    bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fsva.replies.actions import ACTIONS, ActionSpec

    async def run(control: Any, destination: str | None, agent: Agent) -> None: ...

    _isolated(monkeypatch, ACTIONS)
    with pytest.raises(ValueError, match="end_reason"):
        ACTIONS.register("toy_bad", ActionSpec(run, end_reason=bad))
    assert "toy_bad" not in ACTIONS.names()


def test_the_local_end_reason_values_match_the_transport_enum() -> None:
    from fsva.replies.actions import END_REASONS
    from fsva.transport.base import EndReason

    assert set(END_REASONS) == {r.value for r in EndReason}


class _SocketToy(_ToyTransport):
    """Serves one WebSocket route on its declared path; a connection is admitted like mod_earshot's."""

    def routes(self, app: Any, admit: Any, log: Any) -> None:
        from aiohttp import web

        async def handler(request: web.Request) -> web.StreamResponse:
            token = request.headers.get("Authorization", "").removeprefix("Bearer ")
            if admit(request.headers.get("X-Channel-UUID", ""), token) is None:
                return web.Response(status=401)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for _ in ws:
                pass
            return ws

        app.router.add_get(self.path, handler)


async def test_the_selected_transport_declares_the_route_the_worker_serves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import aiohttp
    from aiohttp.test_utils import TestServer

    from fsva.clock import RealClock
    from fsva.worker.factory import fake_providers
    from fsva.worker.transports import TRANSPORTS, select_transport
    from fsva.worker.worker import Worker, WorkerConfig

    toy = _SocketToy()
    _isolated(monkeypatch, TRANSPORTS)
    TRANSPORTS.register("toy", lambda: toy)
    worker = Worker(
        WorkerConfig(static_token="tok"),
        fake_providers(RealClock()),
        transport=select_transport({"FSVA_TRANSPORT": "toy"}),
    )
    server = TestServer(worker.app())
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as http:
            headers = {"Authorization": "Bearer tok", "X-Channel-UUID": "u-toy"}
            ws = await http.ws_connect(server.make_url("/toy"), headers=headers)
            for _ in range(100):
                if "u-toy" in worker.calls:
                    break
                await asyncio.sleep(0.02)
            assert "u-toy" in worker.calls and toy.calls[0] is worker.calls["u-toy"].call
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await http.ws_connect(server.make_url("/earshot"), headers=headers)
            assert e.value.status == 404
            toy.calls[0].fake.hangup()
            await ws.close()
            for _ in range(100):
                if not worker.calls:
                    break
                await asyncio.sleep(0.02)
    finally:
        await server.close()


def test_the_default_route_and_public_url_come_from_the_default_transport() -> None:
    from fsva.worker.transports import default_public_url, select_transport
    from fsva.worker.worker import WorkerConfig

    path = select_transport({}).path
    assert path == "/earshot"
    assert default_public_url().endswith(path) and WorkerConfig().public_url == default_public_url()


def test_the_default_public_host_and_port_come_from_the_environment() -> None:
    from fsva.worker.transports import default_public_url

    assert default_public_url({}) == "ws://host.containers.internal:8765/earshot"
    assert (
        default_public_url({"FSVA_PUBLIC_HOST": "w1", "FSVA_PUBLIC_PORT": "9000"}) == "ws://w1:9000/earshot"
    )


async def test_the_earshot_transport_serves_the_path_it_declares() -> None:
    from aiohttp import web

    from fsva.worker.transports import EarshotTransport

    t = EarshotTransport()
    t.path = "/moved"
    app = web.Application()
    t.routes(app, lambda uuid, token: None, logging.getLogger("t"))
    assert [r.resource.canonical for r in app.router.routes() if r.resource and r.method == "GET"] == [
        "/moved"
    ]


def test_the_public_url_default_follows_the_selected_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsva.worker.main import _config
    from fsva.worker.transports import TRANSPORTS, default_public_url

    _isolated(monkeypatch, TRANSPORTS)
    TRANSPORTS.register("toy", _ToyTransport)
    env = {"FSVA_TRANSPORT": "toy"}
    assert default_public_url(env).endswith("/toy")
    assert _config(env, "tok").public_url.endswith("/toy")
    assert _config({**env, "FSVA_PUBLIC_URL": "ws://h:1/x"}, "tok").public_url == "ws://h:1/x"
