"""placer.py against fakes. The parity table pins the command order of freeswitch/scripts/fsva_place.lua."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from fsva.placement.placer import ATTEMPTS, POLLS, START_OPTS, Granted, Placer

LUA = (Path(__file__).resolve().parents[2] / "freeswitch" / "scripts" / "fsva_place.lua").read_text()
U = "call-uuid-1"
Step = tuple[str, ...]


class FakeChan:
    """Records what the Lua script would send to FreeSWITCH. Reads (getvar, alive) are not recorded."""

    def __init__(
        self,
        uuid: str = U,
        connects: Callable[[str], bool] = lambda url: True,
        start: str = "+OK",
        alive_polls: int | None = None,
        failed_on_read: int | None = None,
    ):
        self.uuid, self.agent = uuid, "support"
        self.steps: list[Step] = []
        self._connects, self._start = connects, start
        self._alive_left = alive_polls
        self._failed_on_read = failed_on_read
        self._reads = 0
        self._url = ""

    async def api(self, cmd: str) -> str:
        self.steps.append(("api", cmd))
        if " start " in cmd:
            self._url = cmd.split(" ")[3]
            return self._start
        if cmd.endswith(" status"):
            return '{"ws_connected":1}' if self._connects(self._url) else '{"ws_connected":0}'
        return "+OK"

    async def getvar(self, name: str) -> str:
        assert name == "earshot_failed"
        self._reads += 1
        return "true" if self._failed_on_read == self._reads else "false"

    async def setvar(self, name: str, value: str) -> None:
        self.steps.append(("setvar", name, value))

    async def park(self) -> None:
        self.steps.append(("park",))

    async def fallback(self) -> None:
        self.steps.append(("fallback",))

    async def alive(self) -> bool:
        if self._alive_left is None:
            return True
        self._alive_left -= 1
        return self._alive_left >= 0


class Reserve:
    """Hands out w1, w2, ... or a busy reason; records the exclude list of each ask."""

    def __init__(self, busy_from: int | None = None, bad: Granted | None = None, boom: bool = False):
        self.asks: list[frozenset[str]] = []
        self._busy_from, self._bad, self._boom = busy_from, bad, boom

    async def __call__(self, call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
        self.asks.append(exclude)
        if self._boom:
            raise RuntimeError("registry bug")
        n = len(self.asks)
        if self._busy_from is not None and n >= self._busy_from:
            return "no_worker"
        return self._bad or Granted(f"w{n}", f"ws://w{n}/earshot", f"tok{n}")


async def _nosleep(_: float) -> None:
    return None


def _start(n: int) -> list[Step]:
    return [
        ("setvar", "earshot_failed", "false"),
        ("setvar", "EARSHOT_AUTH", f"Bearer tok{n}"),
        ("api", f"earshot {U} start ws://w{n}/earshot {START_OPTS}"),
    ]


def _polls(k: int) -> list[Step]:
    return [("api", f"earshot {U} status")] * k


PLACING: Step = ("setvar", "fsva_state", "placing")
CONNECTED: Step = ("setvar", "fsva_state", "connected")
STOP: Step = ("api", f"earshot {U} stop")
HAPPY = [*_start(1), *_polls(1), CONNECTED, ("park",)]
FAIL1 = [*_start(1), *_polls(POLLS), STOP]


async def test_a_false_before_hook_falls_back_with_no_command_sent() -> None:
    async def no() -> bool:
        return False

    chan = FakeChan()
    assert await Placer(chan, Reserve(), before=no).run() == "fallback"
    assert chan.steps == [("fallback",)]


def test_start_options_equal_the_lua_script() -> None:
    m = re.search(r'local START_OPTS = "([^"]*)"\s*\n\s*\.\. "([^"]*)"', LUA)
    assert m is not None
    assert m.group(1) + m.group(2) == START_OPTS


def test_attempts_and_polls_equal_the_lua_script() -> None:
    assert f"for attempt = 1, {ATTEMPTS} do" in LUA
    assert f"for _ = 1, {POLLS} do" in LUA


@dataclass
class Sc:
    name: str
    steps: list[Step]
    outcome: str
    asks: list[set[str]]
    chan: dict[str, Any] = field(default_factory=dict)
    res: dict[str, Any] = field(default_factory=dict)


W2 = {"connects": lambda url: "w2" in url}
BOTH_ASKS = [set(), {"w1"}]
W2_OK = [*_start(2), *_polls(1), CONNECTED, ("park",)]
SCENARIOS = [
    Sc("happy path", [PLACING, *HAPPY], "connected", [set()]),
    Sc("first worker fails, second connects", [PLACING, *FAIL1, *W2_OK], "connected", BOTH_ASKS, W2),
    Sc(
        "both workers fail",
        [PLACING, *FAIL1, *_start(2), *_polls(POLLS), STOP, ("fallback",)],
        "fallback",
        BOTH_ASKS,
        {"connects": lambda url: False},
    ),
    Sc("dispatcher busy", [PLACING, ("fallback",)], "fallback", [set()], res={"busy_from": 1}),
    Sc(
        "dispatcher busy on the second ask",
        [PLACING, *FAIL1, ("fallback",)],
        "fallback",
        BOTH_ASKS,
        {"connects": lambda url: False},
        {"busy_from": 2},
    ),
    Sc(
        "caller hangs up mid-poll: no stop, no fallback",
        [PLACING, *_start(1), *_polls(3)],
        "hangup",
        [set()],
        {"connects": lambda url: False, "alive_polls": 3},
    ),
    # Read 1 of earshot_failed is the poll check, read 2 the recheck after ws_connected.
    Sc(
        "earshot_failed set while polling",
        [PLACING, *_start(1), STOP, *_start(2), *_polls(1), CONNECTED, ("park",)],
        "connected",
        BOTH_ASKS,
        {**W2, "failed_on_read": 1},
    ),
    Sc(
        "earshot_failed set right after connect",
        [PLACING, *_start(1), *_polls(1), CONNECTED, PLACING, STOP, *W2_OK],
        "connected",
        BOTH_ASKS,
        {"failed_on_read": 2},
    ),
    Sc(
        "start refused",
        [PLACING, *_start(1), STOP, *_start(2), STOP, ("fallback",)],
        "fallback",
        BOTH_ASKS,
        {"start": "-ERR no such channel"},
    ),
    Sc("dispatcher raises", [PLACING, ("fallback",)], "fallback", [set()], res={"boom": True}),
]


@pytest.mark.parametrize("sc", [pytest.param(s, id=s.name) for s in SCENARIOS])
async def test_command_sequence_matches_the_lua_script(sc: Sc) -> None:
    chan, reserve = FakeChan(**sc.chan), Reserve(**sc.res)
    assert await Placer(chan, reserve, _nosleep).run() == sc.outcome
    assert chan.steps == sc.steps
    assert [set(a) for a in reserve.asks] == sc.asks


@pytest.mark.parametrize(
    ("uuid", "agent"),
    [
        ("abc\nhangup", "support"),
        ("abc def", "support"),
        ("", "support"),
        ("u" * 65, "support"),
        ("abc;uuid_kill", "support"),
        (U, "support\r\napi hangup"),
        (U, "a b"),
        (U, "x;rm"),
        (U, ""),
        (U + "\n", "support"),  # "$" matches before a trailing newline; only fullmatch refuses it
        (U, "support\n"),
    ],
)
async def test_peer_values_that_could_inject_a_command_are_rejected_before_any_command(
    uuid: str, agent: str
) -> None:
    chan, reserve = FakeChan(uuid=uuid), Reserve()
    chan.agent = agent
    assert await Placer(chan, reserve, _nosleep).run() == "fallback"
    assert chan.steps == [("fallback",)] and reserve.asks == []


@pytest.mark.parametrize(
    "bad",
    [
        Granted("w1", "ws://w1/e extra", "t"),
        Granted("w1", "ws://w1/e\nhangup", "t"),
        Granted("w1", "http://w1/e", "t"),
        Granted("w1", "ws://w1/e", "t\r\nx"),
        Granted("w 1", "ws://w1/e", "t"),
        Granted("w1\n", "ws://w1/e", "t"),
        Granted("w1", "ws://w1/e\n", "t"),
        Granted("w1", "ws://w1/e", "t\n"),
    ],
)
async def test_a_worker_answer_with_unsafe_characters_is_not_used(bad: Granted) -> None:
    chan = FakeChan()
    assert await Placer(chan, Reserve(bad=bad), _nosleep).run() == "fallback"
    assert chan.steps == [PLACING, ("fallback",)]
