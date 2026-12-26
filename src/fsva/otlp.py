"""Helpers shared by tools/trace_call.py and the eval Langfuse sink: ids, Basic auth, TLS."""

from __future__ import annotations

import base64
import hashlib
import ssl
from collections.abc import Mapping
from pathlib import Path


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
