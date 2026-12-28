"""Servers bind loopback unless the operator sets a host."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from fsva.dispatcher import main as dispatcher_main


@pytest.fixture(autouse=True)
def _roster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = {"worker_id": "w", "key_sha256": "0" * 64, "address": "ws://w/e", "agents": [], "max_capacity": 1}
    (tmp_path / "roster.json").write_text(json.dumps({"workers": [entry]}))
    monkeypatch.setenv("FSVA_WORKER_ROSTER", str(tmp_path / "roster.json"))


def test_dispatcher_binds_127_0_0_1_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(web, "run_app", lambda app, **kw: seen.update(kw))
    monkeypatch.setenv("FSVA_DISPATCHER_KEY", "k")
    monkeypatch.delenv("FSVA_DISPATCHER_HOST", raising=False)
    dispatcher_main.main()
    assert seen["host"] == "127.0.0.1"


def test_esl_listener_is_off_unless_a_port_is_set_and_binds_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple[str, int, str]] = []
    monkeypatch.setattr(web, "run_app", lambda app, **kw: None)
    monkeypatch.setattr(
        dispatcher_main, "attach", lambda app, d, host, port, key: started.append((host, port, key))
    )
    monkeypatch.setenv("FSVA_DISPATCHER_KEY", "k")
    monkeypatch.delenv("FSVA_ESL_PORT", raising=False)
    monkeypatch.delenv("FSVA_ESL_BIND", raising=False)
    monkeypatch.delenv("FSVA_ESL_KEY", raising=False)
    dispatcher_main.main()
    assert started == []
    monkeypatch.setenv("FSVA_ESL_PORT", "8022")
    with pytest.raises(SystemExit, match="FSVA_ESL_KEY"):  # a port without a key: fail closed
        dispatcher_main.main()
    assert started == []
    monkeypatch.setenv("FSVA_ESL_KEY", "k")
    dispatcher_main.main()
    assert started == [("127.0.0.1", 8022, "k")]
