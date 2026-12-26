"""Sinks: JSONL has no text by default, Langfuse payload is a fixed allowlist, trace ids match trace_call."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

from fsva.evals.model import Score, trace_id
from fsva.evals.sinks import JsonlSink, LangfuseSink, summary

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("trace_call", ROOT / "tools" / "trace_call.py")
assert spec and spec.loader
tc = importlib.util.module_from_spec(spec)
sys.modules["trace_call"] = tc
spec.loader.exec_module(tc)

UUID = "174fe5a2-ea4b-46cb-aff6-2b6f95e5c356"
TID = trace_id(UUID)


def test_trace_id_equals_trace_call_otlp_trace_id() -> None:
    doc = tc.to_otlp([tc.Event(1.0, "worker", "call_started", uuid=UUID)])
    assert doc["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"] == TID
    assert TID == hashlib.sha256(UUID.encode()).hexdigest()[:32]


def test_jsonl_has_no_text_by_default_and_flags_judge_scores(tmp_path: Path) -> None:
    out = tmp_path / "run.jsonl"
    JsonlSink(out, judge_reliable=False).write(
        [Score("a", "any_of", 1.0, "bool", None), Score("a", "judge.grounded", 0.0, "bool", None)]
    )
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert rows[0] == {"case_id": "a", "name": "any_of", "value": 1.0, "kind": "bool", "trace_id": None}
    assert rows[1]["judge_reliable"] is False and "judge_reliable" not in rows[0]


def test_jsonl_keep_text_adds_only_what_the_owner_passed(tmp_path: Path) -> None:
    out = tmp_path / "run.jsonl"
    JsonlSink(out, texts={"a": {"replies": ["hi"]}}).write([Score("a", "any_of", 1.0, "bool", None)])
    assert json.loads(out.read_text())["text"] == {"replies": ["hi"]}


def test_summary_table_shows_pass_rates() -> None:
    text = summary([Score("a", "any_of", 1.0, "bool", None), Score("b", "any_of", 0.0, "bool", None)])
    assert "any_of" in text and "1/2" in text and "50%" in text


def test_summary_counts_judge_errors_instead_of_a_pass_rate() -> None:
    text = summary([Score("a", "judge_error.grounded", 1.0, "bool", None)])
    assert "judge_error.grounded: 1 errors" in text and "100%" not in text
    assert " E" in text


class Wire:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, str], list[dict[str, object]]]] = []

    def __call__(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        self.sent.append((url, headers, json.loads(body)))
        return 202


def test_langfuse_payload_is_the_exact_allowlist() -> None:
    wire = Wire()
    LangfuseSink("https://lf.example/", "Basic abc", send=wire).write(
        [
            Score("a", "any_of", 1.0, "bool", TID),
            Score("a", "first_token_ms", 812.0, "numeric", TID),
        ]
    )
    url, headers, body = wire.sent[0]
    assert url == "https://lf.example/api/public/scores" and headers["Authorization"] == "Basic abc"
    assert isinstance(body, list) and len(body) == 2
    assert set(body[0]) == {"id", "traceId", "name", "value", "dataType"}
    assert body[0] == {
        "id": hashlib.sha256(f"{TID}/eval.any_of".encode()).hexdigest(),
        "traceId": TID,
        "name": "eval.any_of",
        "value": 1,
        "dataType": "BOOLEAN",
    }
    assert body[1]["dataType"] == "NUMERIC" and body[1]["value"] == 812.0


def test_langfuse_skips_text_runner_scores_and_never_posts_judge_scores() -> None:
    wire = Wire()
    LangfuseSink("https://lf.example", "Basic abc", send=wire).write(
        [
            Score("a", "any_of", 1.0, "bool", None),  # TextRunner: no trace
            Score("a", "judge.grounded", 1.0, "bool", TID),  # judge: never posted
            Score("a", "judge_error.grounded", 1.0, "bool", TID),
        ]
    )
    assert wire.sent == []


def test_summary_shows_k_only_when_repeated() -> None:
    s = [Score("a", "any_of", 1.0, "bool", None)]
    assert "pass^3" in summary(s, 3) and "pass^" not in summary(s)
