"""Helpers shared by tools/trace_call.py and the eval Langfuse sink: ids, Basic auth, TLS."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple


def hash_id(seed: str, n: int) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:n]


def basic_auth(user_file: str | Path, password_file: str | Path) -> str:
    """Build the Authorization header at run time. The values stay in the files, never in the repo or a log."""
    user = Path(user_file).expanduser().read_text().strip()
    password = Path(password_file).expanduser().read_text().strip()
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def ssl_context(env: Mapping[str, str]) -> ssl.SSLContext:
    """Certificate and host name checks stay on. OTEL_EXPORTER_OTLP_CERTIFICATE names the CA file to trust."""
    ca = env.get("OTEL_EXPORTER_OTLP_CERTIFICATE")
    if ca:
        Path(ca).expanduser().read_bytes()  # a missing file is an error, not a fall back to the system CAs
    return ssl.create_default_context(cafile=str(Path(ca).expanduser()) if ca else None)


class Langfuse(NamedTuple):
    url: str  # base URL, for /api/public/scores
    otlp: str  # OTLP/HTTP base URL, for /v1/traces
    auth: str
    ctx: ssl.SSLContext


def langfuse_from(url: str, auth: str, ctx: ssl.SSLContext) -> Langfuse:
    base = url.rstrip("/")
    return Langfuse(base, base + "/api/public/otel", auth, ctx)


def langfuse_config(env: Mapping[str, str] | None = None) -> Langfuse | None:
    """Tracing config from files at run time. None when the key files are missing: tracing is off, not an error.

    FSVA_LANGFUSE_DIR (default ~/.config/fs-voice-agent-langfuse) holds public_key, secret_key and ca.crt.
    FSVA_LANGFUSE_URL defaults to https://127.0.0.1:3000.
    """
    e = os.environ if env is None else env
    d = Path(e.get("FSVA_LANGFUSE_DIR") or "~/.config/fs-voice-agent-langfuse").expanduser()
    if not (d / "public_key").is_file() or not (d / "secret_key").is_file():
        return None
    ca = d / "ca.crt"
    ctx = ssl_context({"OTEL_EXPORTER_OTLP_CERTIFICATE": str(ca)} if ca.is_file() else {})
    url = e.get("FSVA_LANGFUSE_URL") or "https://127.0.0.1:3000"
    return langfuse_from(url, basic_auth(d / "public_key", d / "secret_key"), ctx)


Send = Callable[[str, bytes, dict[str, str]], int]


def post_traces(cfg: Langfuse, doc: dict[str, Any], send: Send | None = None) -> None:
    """POST one OTLP/HTTP JSON document. Raises RuntimeError on any status but 200 or 202."""
    headers = {"Content-Type": "application/json", "Authorization": cfg.auth}
    body = json.dumps(doc).encode()
    url = cfg.otlp + "/v1/traces"
    if send:
        status = send(url, body, headers)
    else:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, body, headers), timeout=10, context=cfg.ctx
            ) as r:
                status = int(r.status)
        except urllib.error.HTTPError as e:
            status = e.code
    if status not in (200, 202):
        raise RuntimeError(f"langfuse did not accept the trace: HTTP {status}")
