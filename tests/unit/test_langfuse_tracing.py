"""Tracing config and eval traces: files at run time, no text in spans, same trace id as the scores, no network."""

import json
import urllib.request
from pathlib import Path

import pytest

from fsva.evals.__main__ import amain
from fsva.evals.checks import run_checks
from fsva.evals.model import Case, Observation
from fsva.evals.trace import TraceSink, case_trace
from fsva.otlp import langfuse_config

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "SENTINEL-caller-said-this-555-0100"
KEY = "pk-fake-value"


def _dir(tmp_path: Path) -> Path:
    d = tmp_path / "lf"
    d.mkdir()
    (d / "public_key").write_text(KEY + "\n")
    (d / "secret_key").write_text("sk-fake-value\n")
    return d


def test_config_is_none_without_key_files(tmp_path: Path) -> None:
    assert langfuse_config({"FSVA_LANGFUSE_DIR": str(tmp_path)}) is None


def test_config_builds_auth_and_urls_without_leaking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = langfuse_config({"FSVA_LANGFUSE_DIR": str(_dir(tmp_path)), "FSVA_LANGFUSE_URL": "https://lf.test/"})
    assert cfg and cfg.url == "https://lf.test" and cfg.otlp == "https://lf.test/api/public/otel"
    assert cfg.auth.startswith("Basic ") and cfg.ctx.check_hostname
    assert KEY not in repr(cfg.url) + repr(cfg.otlp) and KEY not in capsys.readouterr().out


CASE = Case(id="c1", turns=(SENTINEL,), any_of=("x",))
OBS = Observation(
    replies=(SENTINEL,), tools=("lookup", "TIMEOUT"), end="none", timings_ms={"llm_first_token_ms": 5}
)


def test_case_trace_has_no_text_and_shares_the_score_trace_id() -> None:
    obs = Observation(OBS.replies, OBS.tools, OBS.end, OBS.timings_ms, "run-1")
    scores = run_checks(CASE, obs)
    meta = {"agent": "support", "model": "m", "prompt_version": "v1"}
    doc = case_trace(CASE, obs, scores, meta, (10.0, 11.5))
    text = json.dumps(doc)
    assert SENTINEL not in text and "555" not in text
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "eval case c1" and len(spans) == 3
    assert {s["traceId"] for s in spans} == {scores[0].trace_id}
    root = {a["key"]: a["value"]["stringValue"] for a in spans[0]["attributes"]}
    assert root["latency_ms"] == "1500" and root["checks.failed"] == "any_of" and root["model"] == "m"


def test_trace_sink_posts_each_doc_with_the_auth_header(tmp_path: Path) -> None:
    cfg = langfuse_config({"FSVA_LANGFUSE_DIR": str(_dir(tmp_path))})
    assert cfg
    sent: list[tuple[str, dict[str, str]]] = []

    def send(u: str, b: bytes, h: dict[str, str]) -> int:
        sent.append((u, h))
        return 200

    TraceSink(cfg, [{"a": 1}], send).write([])
    assert sent[0][0] == "https://127.0.0.1:3000/api/public/otel/v1/traces" and "Authorization" in sent[0][1]


async def test_offline_run_posts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FSVA_LANGFUSE_DIR", str(_dir(tmp_path)))

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("network call")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    args = ["--cases", str(ROOT / "evals" / "support.toml"), "--runner", "fake", "--no-judge"]
    assert await amain([*args, "--langfuse", "--out", str(tmp_path / "o.jsonl")]) == 0
