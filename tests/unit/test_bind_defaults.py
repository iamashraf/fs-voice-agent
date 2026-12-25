"""Servers bind loopback unless the operator sets a host."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web

from fsva.dispatcher import main as dispatcher_main


def test_dispatcher_binds_127_0_0_1_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(web, "run_app", lambda app, **kw: seen.update(kw))
    monkeypatch.setenv("FSVA_DISPATCHER_KEY", "k")
    monkeypatch.delenv("FSVA_DISPATCHER_HOST", raising=False)
    dispatcher_main.main()
    assert seen["host"] == "127.0.0.1"
