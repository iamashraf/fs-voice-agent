"""One OTLP trace per live eval case. Ids, outcomes, timings and tool names only: no caller or reply text."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from fsva.evals.model import Case, Observation, Score, trace_id
from fsva.otlp import Langfuse, Send, hash_id, post_traces


def _span(
    tid: str, name: str, window: tuple[float, float], parent: str | None, attrs: dict[str, Any]
) -> dict[str, Any]:
    start, end = window
    s: dict[str, Any] = {
        "traceId": tid,
        "spanId": hash_id(f"{tid}/{name}/{parent}/{start}", 16),
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(int(start * 1e9)),
        "endTimeUnixNano": str(int(max(end, start + 0.001) * 1e9)),
        "attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in attrs.items()],
    }
    if parent:
        s["parentSpanId"] = parent
    return s


def _io(inp: Any, out: Any) -> dict[str, str]:
    return {
        "langfuse.observation.input": json.dumps(inp, separators=(",", ":")),
        "langfuse.observation.output": json.dumps(out, separators=(",", ":")),
    }


def case_trace(
    case: Case,
    obs: Observation,
    scores: Sequence[Score],
    meta: dict[str, str],
    window: tuple[float, float],
) -> dict[str, Any]:
    """meta: agent, model, prompt_version. window: start and end, epoch seconds. Case text is never read."""
    start, end = window
    tid = trace_id(obs.call_uuid or case.id)
    passed = [s.name for s in scores if s.value == 1.0]
    failed = [s.name for s in scores if s.value != 1.0]
    name = f"eval case {case.id}"
    attrs = {
        "case.id": case.id,
        **meta,
        "turns": len(case.turns),
        "latency_ms": round((end - start) * 1000),
        "checks.passed": ",".join(passed),
        "checks.failed": ",".join(failed),
        **obs.timings_ms,
        "langfuse.trace.name": name,
        **_io({"case.id": case.id}, {"passed": passed, "failed": failed}),
    }
    root = _span(tid, name, window, None, attrs)
    spans = [root]
    for tool in obs.tools:
        ok = tool != "TIMEOUT"
        spans.append(_span(tid, f"tool {tool}", window, root["spanId"], {"name": tool, "ok": ok}))
    resource = {"attributes": [{"key": "service.name", "value": {"stringValue": "fs-voice-agent"}}]}
    return {
        "resourceSpans": [
            {"resource": resource, "scopeSpans": [{"scope": {"name": "fsva.evals"}, "spans": spans}]}
        ]
    }


class TraceSink:
    """Posts each case trace. Placed before LangfuseSink so the scores find their trace."""

    def __init__(self, cfg: Langfuse, docs: Sequence[dict[str, Any]], send: Send | None = None):
        self._cfg = cfg
        self._docs = docs
        self._send = send

    def write(self, scores: Sequence[Score]) -> None:
        for doc in self._docs:
            post_traces(self._cfg, doc, self._send)
