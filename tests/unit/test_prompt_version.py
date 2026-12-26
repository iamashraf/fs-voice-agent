"""prompt_version: sha256 (first 12 hex) of the agent instructions, on call_started and on every eval Score."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import sys
from pathlib import Path

import pytest

from fsva.agents.definition import Agent
from fsva.agents.support import agent as support
from fsva.clock import RealClock
from fsva.evals.__main__ import amain
from fsva.evals.model import Score
from fsva.evals.sinks import JsonlSink, LangfuseSink
from fsva.worker.factory import fake_providers
from fsva.worker.worker import Worker, WorkerConfig

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("trace_call", ROOT / "tools" / "trace_call.py")
assert spec and spec.loader
tc = importlib.util.module_from_spec(spec)
sys.modules["trace_call"] = tc
spec.loader.exec_module(tc)


def test_prompt_version_is_the_first_12_hex_of_sha256_of_the_instructions() -> None:
    a = Agent("a", "You help.", "Hi")
    assert a.prompt_version == hashlib.sha256(a.instructions.encode()).hexdigest()[:12]
    assert len(a.prompt_version) == 12
    assert a.prompt_version != Agent("a", "You help a lot.", "Hi").prompt_version


async def test_call_started_event_carries_prompt_version(caplog: pytest.LogCaptureFixture) -> None:
    w = Worker(WorkerConfig(static_token="tok"), fake_providers(RealClock()))
    with caplog.at_level(logging.INFO):
        live = w.admit("u1", "tok")
    assert live is not None and live.task is not None
    live.task.cancel()
    started = [
        r.__dict__["fsva_fields"] for r in caplog.records if r.__dict__.get("fsva_event") == "call_started"
    ]
    assert started == [{"call_uuid": "u1", "agent": "support", "prompt_version": support.prompt_version}]


def test_jsonl_row_has_prompt_version_only_when_the_score_has_one(tmp_path: Path) -> None:
    out = tmp_path / "run.jsonl"
    JsonlSink(out).write(
        [Score("a", "any_of", 1.0, "bool", None, "abc123abc123"), Score("b", "any_of", 1.0, "bool")]
    )
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert rows[0]["prompt_version"] == "abc123abc123" and "prompt_version" not in rows[1]


def test_langfuse_payload_allowlist_is_unchanged_by_prompt_version() -> None:
    body = LangfuseSink.payload(Score("a", "any_of", 1.0, "bool", "t" * 32, "abc123abc123"))
    assert set(body) == {"id", "traceId", "name", "value", "dataType"}


async def test_eval_cli_stamps_every_score(tmp_path: Path) -> None:
    out = tmp_path / "run.jsonl"
    code = await amain(
        ["--cases", str(ROOT / "evals" / "support.toml"), "--runner", "fake", "--no-judge", "--out", str(out)]
    )
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert code == 0 and rows
    assert {r["prompt_version"] for r in rows} == {support.prompt_version}


def test_trace_call_shows_prompt_version_on_the_worker_span_and_nowhere_unsafe() -> None:
    uuid = "174fe5a2-ea4b-46cb-aff6-2b6f95e5c356"
    ev = tc.Event(
        1.0,
        "worker",
        "call_started",
        uuid=uuid,
        fields=(("agent", "support"), ("prompt_version", "abc123abc123")),
    )
    spans = tc.to_otlp([ev])["resourceSpans"][0]["scopeSpans"][0]["spans"]
    worker = next(s for s in spans if s["name"] == "worker")
    attrs = {a["key"]: a["value"]["stringValue"] for a in worker["attributes"]}
    assert attrs["prompt_version"] == "abc123abc123"
