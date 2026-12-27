"""Join Kamailio, FreeSWITCH, dispatcher and worker logs for one call into a timeline or an OTLP trace.

    uv run python tools/trace_call.py <sip-call-id or call uuid>            # reads podman logs
    uv run python tools/trace_call.py <id> --logs demo/raw                  # reads saved <hop>.log files
    uv run python tools/trace_call.py <id> --otlp http://localhost:4318          # also POST the trace (OTLP/HTTP JSON)

The SIP Call-ID ties Kamailio to FreeSWITCH. The FreeSWITCH call uuid ties FreeSWITCH to the dispatcher
and the worker. Kamailio and FreeSWITCH lines have no epoch field, so their clocks are read as UTC.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fsva.otlp import basic_auth, langfuse_config, ssl_context
from fsva.otlp import hash_id as _id
from fsva.reasons import Reason

HOPS = ("kamailio", "freeswitch", "dispatcher", "worker")
_PREFIX = re.compile(r"^(\d{4}-\d\d-\d\dT\S+)\s+")  # added by podman logs -t
_KAM = re.compile(r"INVITE (\S+) from (\S+) callid=(\S+)")
_FS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+).*?(fsva_(?:place|direct)) (\S+) (.*)$")


@dataclass(frozen=True)
class Event:
    ts: float
    hop: str
    what: str
    uuid: str = ""
    cid: str = ""
    fields: tuple[tuple[str, Any], ...] = ()


def _epoch(text: str) -> float:
    """Parse "2026-12-25T11:35:51.05123456-06:00", "...Z" or a naive "2026-12-25 17:35:51.06" (read as UTC)."""
    clean = re.sub(r"(\.\d{6})\d+", r"\1", text).replace(" ", "T")
    dt = datetime.fromisoformat(clean)
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp()


def _parse_line(hop: str, raw: str) -> Event | None:
    prefix = _PREFIX.match(raw)
    line = raw[prefix.end() :] if prefix else raw
    line = line.strip()
    if hop in ("dispatcher", "worker"):
        if not line.startswith("{"):
            return None
        d = json.loads(line)
        uuid = d.get("call_uuid") or d.get("call_id") or ""
        extra = {k: v for k, v in d.items() if k not in ("ts", "level", "event", "call_uuid", "call_id")}
        return Event(d["ts"], hop, d["event"], uuid, fields=tuple(extra.items()))
    if hop == "kamailio":
        m = _KAM.search(line)
        if not m or not prefix:
            return None
        return Event(_epoch(prefix.group(1)), hop, f"INVITE {m.group(1)} from {m.group(2)}", cid=m.group(3))
    m = _FS.match(line)
    if not m:
        return None
    rest = m.group(4)
    cid = rest.removeprefix("sip_call_id=") if rest.startswith("sip_call_id=") else ""
    return Event(_epoch(m.group(1)), hop, f"{m.group(2)} {rest}", uuid=m.group(3), cid=cid)


def parse(logs: dict[str, str]) -> list[Event]:
    out: list[Event] = []
    for hop, text in logs.items():
        for raw in text.splitlines():
            try:
                ev = _parse_line(hop, raw)
            except (ValueError, KeyError):
                ev = None
            if ev:
                out.append(ev)
    return out


def trace(logs: dict[str, str], ident: str) -> list[Event]:
    events = parse(logs)
    uuids = {ident}
    cids = {ident}
    for e in events:  # FreeSWITCH's sip_call_id line is the only place both ids appear together
        if e.hop == "freeswitch" and e.cid and (e.cid == ident or e.uuid == ident):
            uuids.add(e.uuid)
            cids.add(e.cid)
    keep = [e for e in events if (e.cid in cids and e.cid) or (e.uuid in uuids and e.uuid)]
    first_fs = min((e.ts for e in keep if e.hop == "freeswitch"), default=None)
    if (
        first_fs is not None
    ):  # Kamailio's time is when podman read its line; the relay happened before placement
        keep = [replace(e, ts=min(e.ts, first_fs - 0.001)) if e.hop == "kamailio" else e for e in keep]
    return sorted(keep, key=lambda e: e.ts)


def render(events: list[Event]) -> str:
    if not events:
        return "no events for that id\n"
    t0 = events[0].ts
    lines = []
    for e in events:
        extra = " ".join(f"{k}={v}" for k, v in e.fields)
        lines.append(f"+{(e.ts - t0) * 1000:8.0f} ms  {e.hop:<10}  {e.what} {extra}".rstrip())
    return "\n".join(lines) + "\n"


def _span(  # noqa: PLR0913  mirrors the OTLP span fields
    trace_id: str, name: str, start: float, end: float, parent: str | None, attrs: dict[str, Any]
) -> dict[str, Any]:
    s: dict[str, Any] = {
        "traceId": trace_id,
        "spanId": _id(f"{trace_id}/{name}/{start}", 16),
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(int(start * 1e9)),
        "endTimeUnixNano": str(int(max(end, start + 0.001) * 1e9)),
        "attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in attrs.items()],
    }
    if parent:
        s["parentSpanId"] = parent
    return s


_SAFE_FIELDS = {
    "turn_id", "outcome", "fixed", "reason", "turns", "interruptions", "dropped_frames", "gap_frames",
    "worker_id", "agent", "since_agent_ms", "caller_dbfs", "name", "ok", "prompt_version", "tool",
}  # fmt: skip


def _safe(fields: dict[str, Any]) -> dict[str, Any]:
    """Only ids, outcomes and timings leave the machine. Caller text, numbers and addresses never do."""
    return {k: v for k, v in fields.items() if k in _SAFE_FIELDS or k.endswith("_ms")}


def _name(e: Event) -> str:
    if e.what == "reason":
        f = dict(e.fields)
        return " ".join(["reason", str(f.get("reason")), *([str(f["tool"])] if "tool" in f else [])])
    # The Kamailio line holds the dialled URI and the caller IP. A Call-ID can end in the caller's host.
    if e.hop == "kamailio":
        return "INVITE"
    if e.hop == "freeswitch":
        return _fs_name(e.what)
    return e.what


_FS_LINES = (  # closed set: a Lua log line maps to one of these names, never to its free-text tail
    ("sip_call_id=", "sip_call_id"),
    ("connected to worker ", "connected"),
    ("earshot start refused:", "refused"),
    ("fallback:", "fallback"),
)


def _fs_name(what: str) -> str:
    """Name a FreeSWITCH log line. Tails carry FreeSWITCH replies, worker URLs and addresses: only a Reason survives."""
    script, _, rest = what.partition(" ")
    if re.fullmatch(r"worker \S+ not connected", rest):
        return f"{script} not connected"
    for prefix, name in _FS_LINES:
        if rest.startswith(prefix):
            tail = rest[len(prefix) :].strip()
            return (
                f"{script} {name} {tail}"
                if name == "fallback" and tail in set(Reason)
                else f"{script} {name}"
            )
    return f"{script} other"


def _io(inp: Any, out: Any) -> dict[str, str]:
    """Langfuse shows these as the span's Input and Output. Ids, outcomes and timings only."""
    return {
        "langfuse.observation.input": json.dumps(inp, separators=(",", ":")),
        "langfuse.observation.output": json.dumps(out, separators=(",", ":")),
    }


def to_otlp(events: list[Event], service: str = "fs-voice-agent") -> dict[str, Any]:
    uuid = next((e.uuid for e in events if e.uuid), "")
    cid = next((e.cid for e in events if e.cid), "")
    tid = _id(uuid or cid, 32)
    root = _span(
        tid,
        "call",
        events[0].ts,
        events[-1].ts,
        None,
        {
            "call.uuid": uuid,
            "sip.call_id": cid.split("@")[0],
            "langfuse.session.id": uuid,
            "langfuse.trace.name": "call",
            **_io(
                {"call.uuid": uuid, "sip.call_id": cid.split("@")[0]},
                _safe(next((dict(e.fields) for e in reversed(events) if e.what == "call_finished"), {}))
                or "ended",
            ),
        },
    )
    spans = [root]
    for hop in HOPS:
        hop_events = [e for e in events if e.hop == hop]
        if hop_events:
            names = [_name(e) for e in hop_events]
            merged = _safe({k: v for e in hop_events for k, v in e.fields})
            attrs = {
                "events": "; ".join(names),
                **_io({"events": names}, merged or {"last_event": names[-1]}),
            }
            reasons = [str(dict(e.fields).get("reason")) for e in hop_events if e.what == "reason"]
            if reasons:
                attrs["reasons"] = ", ".join(reasons)
            if "prompt_version" in merged:
                attrs["prompt_version"] = merged["prompt_version"]
            spans.append(_span(tid, hop, hop_events[0].ts, hop_events[-1].ts, root["spanId"], attrs))
    committed = {dict(e.fields).get("turn_id"): e.ts for e in events if e.what == "turn_committed"}
    for e in events:
        if e.what == "turn":
            f = dict(e.fields)
            spans.append(
                _span(
                    tid,
                    f"turn {f.get('turn_id')}",
                    committed.get(f.get("turn_id"), e.ts),
                    e.ts,
                    root["spanId"],
                    {**_safe(f), **_io({"turn_id": f.get("turn_id")}, _safe(f))},
                )
            )
    resource = {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}
    return {
        "resourceSpans": [
            {"resource": resource, "scopeSpans": [{"scope": {"name": "fsva.trace_call"}, "spans": spans}]}
        ]
    }


def _collect(logs_dir: str | None) -> dict[str, str]:
    logs = {}
    for hop in HOPS:
        if logs_dir:
            path = Path(logs_dir) / f"{hop}.log"
            logs[hop] = path.read_text() if path.exists() else ""
        else:
            logs[hop] = subprocess.run(
                ["podman", "logs", "-t", f"fsva-{hop}-1"], capture_output=True, text=True
            ).stdout
    return logs


def _post(
    endpoint: str, doc: dict[str, Any], auth: str | None = None, ctx: ssl.SSLContext | None = None
) -> None:
    headers = {"Content-Type": "application/json"}
    for pair in filter(None, os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "").split(",")):
        k, _, v = pair.partition("=")
        headers[k.strip()] = v.strip()
    if auth:
        headers["Authorization"] = auth
    req = urllib.request.Request(endpoint.rstrip("/") + "/v1/traces", json.dumps(doc).encode(), headers)
    ctx = ctx or (ssl_context(os.environ) if endpoint.startswith("https") else None)
    try:
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
            print(f"posted trace: HTTP {r.status}")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"trace not accepted: HTTP {e.code} {e.read(200).decode(errors='replace')}") from e


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("id", help="SIP Call-ID or call uuid")
    p.add_argument("--logs", help="directory with kamailio.log, freeswitch.log, dispatcher.log, worker.log")
    p.add_argument(
        "--otlp",
        help="OTLP/HTTP base URL; also reads OTEL_EXPORTER_OTLP_HEADERS and, for https, OTEL_EXPORTER_OTLP_CERTIFICATE",
    )
    p.add_argument(
        "--basic-auth-files",
        nargs=2,
        metavar=("USER_FILE", "PASSWORD_FILE"),
        help="files holding the Basic auth user and password",
    )
    p.add_argument(
        "--langfuse",
        action="store_true",
        help="post to Langfuse, config from FSVA_LANGFUSE_DIR and FSVA_LANGFUSE_URL",
    )
    a = p.parse_args()
    events = trace(_collect(a.logs), a.id)
    sys.stdout.write(render(events))
    cfg = langfuse_config() if a.langfuse else None
    if a.langfuse and not cfg:
        raise SystemExit("no Langfuse key files: see docs/real-call.md, Tracing")
    if events and (cfg or a.otlp):
        auth = cfg.auth if cfg else basic_auth(*a.basic_auth_files) if a.basic_auth_files else None
        _post(cfg.otlp if cfg else a.otlp, to_otlp(events), auth, cfg.ctx if cfg else None)
    return 0 if events else 1


if __name__ == "__main__":
    raise SystemExit(main())
