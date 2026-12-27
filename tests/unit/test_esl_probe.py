"""tools/esl_probe.py: a fake FreeSWITCH that connects to the ESL port with a chosen key and reports what it got back."""

import importlib.util
from pathlib import Path
from types import ModuleType

from fsva.placement.placer import Granted
from fsva.placement.serve import EslServer

KEY = "probe-test-key"


def _probe() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "esl_probe", Path(__file__).resolve().parents[2] / "tools" / "esl_probe.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _busy(call_uuid: str, agent: str, exclude: frozenset[str]) -> Granted | str:
    return "no_worker"


async def _serve() -> tuple[EslServer, int]:
    s = EslServer(_busy, "127.0.0.1", 0, KEY)
    return s, await s.start()


async def test_the_right_key_gets_a_reply_so_the_probe_can_see_a_leak() -> None:
    s, port = await _serve()
    res = await _probe().probe(
        "127.0.0.1", port, KEY, wait_s=1
    )  # the probe never answers the server, so no close
    await s.close()
    assert res["server sent nothing"] is False


async def test_a_wrong_key_and_no_key_get_nothing_and_a_closed_connection() -> None:
    s, port = await _serve()
    for key in ("wrong", None):
        res = await _probe().probe("127.0.0.1", port, key)
        assert res == {"server sent nothing": True, "server closed the connection": True}, key
    await s.close()
