"""Score sinks. None of them writes caller or reply text unless the owner asks for it."""

from __future__ import annotations

import hashlib
import json
import ssl
import urllib.error
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from fsva.evals.model import Score
from fsva.otlp import ssl_context


class Sink(Protocol):
    def write(self, scores: Sequence[Score]) -> None: ...


def is_judge(s: Score) -> bool:
    return s.name.startswith("judge")


class JsonlSink:
    """One JSON line per score. texts (case id -> text to keep) is passed only with --keep-text."""

    def __init__(
        self,
        path: str | Path,
        judge_reliable: bool | None = None,
        texts: Mapping[str, Mapping[str, Any]] | None = None,
    ):
        self._path = Path(path)
        self._reliable = judge_reliable
        self._texts = texts

    def write(self, scores: Sequence[Score]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for s in scores:
            row: dict[str, Any] = {
                "case_id": s.case_id,
                "name": s.name,
                "value": s.value,
                "kind": s.kind,
                "trace_id": s.trace_id,
            }
            if s.prompt_version:
                row["prompt_version"] = s.prompt_version
            if is_judge(s) and self._reliable is not None:
                row["judge_reliable"] = self._reliable
            if self._texts is not None and s.case_id in self._texts:
                row["text"] = self._texts[s.case_id]
            lines.append(json.dumps(row))
        self._path.write_text("\n".join(lines) + "\n")


def _cell(value: float | None, name: str) -> str:
    """P pass, F fail, - not applicable. A judge_error score of 1.0 is an error, so it shows E."""
    if value is None:
        return "-"
    if name.startswith("judge_error"):
        return "E"
    return "P" if value == 1.0 else "F"


def summary(scores: Sequence[Score], k: int = 1) -> str:
    """Case by check grid, then pass rate per check. P pass, F fail, - not applicable. k > 1: pass^k."""
    names = sorted({s.name for s in scores})
    by: dict[tuple[str, str], float] = {(s.case_id, s.name): s.value for s in scores}
    cases = list(dict.fromkeys(s.case_id for s in scores))
    width = max([len(c) for c in cases] + [4])
    rows = [f"pass^{k}: a check passes only if all {k} runs pass"] if k > 1 else []
    rows.append(" " * width + " " + " ".join(names))
    for c in cases:
        cells = [_cell(by.get((c, n)), n) for n in names]
        rows.append(
            c.ljust(width) + " " + " ".join(cell.center(len(n)) for cell, n in zip(cells, names, strict=True))
        )
    tally: dict[str, list[float]] = defaultdict(list)
    for s in scores:
        tally[s.name].append(s.value)
    rows.append("")
    for n in names:
        vals = tally[n]
        ok = sum(v == 1.0 for v in vals)
        rows.append(
            f"{n}: {ok} errors"
            if n.startswith("judge_error")
            else f"{n}: {ok}/{len(vals)} ({100 * ok // len(vals)}%)"
        )
    return "\n".join(rows)


Send = Callable[[str, bytes, dict[str, str]], int]
_KEYS = ("id", "traceId", "name", "value", "dataType")  # the whole payload; nothing else is ever sent


class LangfuseSink:
    """POST {base}/api/public/scores (a JSON array). Only scores of a SIP call (they carry a trace id) go out.

    Judge scores never go out: they stay in the JSONL file.
    """

    def __init__(self, base_url: str, auth: str, send: Send | None = None, ctx: ssl.SSLContext | None = None):
        self._url = base_url.rstrip("/") + "/api/public/scores"
        self._auth = auth
        self._ctx = ctx
        self._send = send or self._urlopen

    def _urlopen(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        req = urllib.request.Request(url, body, headers)
        try:
            with urllib.request.urlopen(req, timeout=10, context=self._ctx) as r:
                return int(r.status)
        except urllib.error.HTTPError as e:
            return e.code

    @staticmethod
    def payload(s: Score) -> dict[str, Any]:
        name = f"eval.{s.name}"
        out: dict[str, Any] = {
            "id": hashlib.sha256(f"{s.trace_id}/{name}".encode()).hexdigest(),
            "traceId": s.trace_id,
            "name": name,
            "value": int(s.value) if s.kind == "bool" else s.value,
            "dataType": "BOOLEAN" if s.kind == "bool" else "NUMERIC",
        }
        return {k: out[k] for k in _KEYS}

    def write(self, scores: Sequence[Score]) -> None:
        body = [self.payload(s) for s in scores if s.trace_id and not is_judge(s)]
        if not body:
            return
        headers = {"Content-Type": "application/json", "Authorization": self._auth}
        status = self._send(self._url, json.dumps(body).encode(), headers)
        if status not in (200, 202):  # 207 means some scores were rejected; do not retry the batch
            raise RuntimeError(f"langfuse did not accept all scores: HTTP {status}")


def langfuse_context(ca: str | None) -> ssl.SSLContext:
    return ssl_context({"OTEL_EXPORTER_OTLP_CERTIFICATE": ca} if ca else {})
