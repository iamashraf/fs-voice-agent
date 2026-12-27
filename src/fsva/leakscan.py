"""Find secrets in captured FreeSWITCH events and logs, in the forms they travel in.

Pure: no I/O, no session code. A Hit names the needle, the form and the blob it was found in. It never holds the value.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

MIN_LEN = 8  # a shorter needle matches by chance


class Blind(Exception):
    """The capture cannot show a leak: no data, or a planted canary was not in it."""


@dataclass(frozen=True)
class Hit:
    needle: str  # the needle's name
    form: str  # raw, url, url-full, base64 or base64url
    source: str  # the blob's name, for example esl:API or log:freeswitch


def _b64(raw: bytes, urlsafe: bool) -> list[bytes]:
    """The needle as base64 at each of the 3 alignments it can have inside a longer base64 string."""
    enc = base64.urlsafe_b64encode if urlsafe else base64.b64encode
    out = []
    for off in range(3):
        text = enc(b"\0" * off + raw).decode()
        head = (0, 2, 3)[off]  # leading chars that depend on bytes before the needle
        tail = 1 if (off + len(raw)) % 3 else 0  # last char depends on bytes after it
        out.append(text.rstrip("=")[head : len(text.rstrip("=")) - tail].encode())
    return out


def _variants(secret: str) -> dict[str, list[bytes]]:
    raw = secret.encode()
    full = "".join(f"%{b:02X}" for b in raw)
    v = {"raw": [raw]}
    mod_curl = quote(secret, safe="-_.~")  # fsva_place.lua enc(): everything but unreserved
    if mod_curl != secret:
        v["url"] = [mod_curl.encode(), mod_curl.lower().encode()]
    v["url-full"] = [full.encode(), full.lower().encode()]
    v["base64"] = _b64(raw, urlsafe=False)
    if (u := _b64(raw, urlsafe=True)) != v["base64"]:  # same text when no + or / is involved
        v["base64url"] = u
    return v


def _check(kind: str, values: Mapping[str, str]) -> None:
    for name, value in values.items():
        if len(value) < MIN_LEN:
            raise ValueError(f"{kind} {name!r} is shorter than {MIN_LEN} characters")


def _bytes(blob: bytes | str) -> bytes:
    return blob if isinstance(blob, bytes) else blob.encode()


def scan(
    blobs: Mapping[str, bytes | str],
    needles: Mapping[str, str],
    canaries: Mapping[str, str] | None = None,
) -> list[Hit]:
    """Hits for each needle, form and blob. Raises Blind if there is no data or a canary is not in it, raw."""
    canaries = canaries or {}
    _check("needle", needles)
    _check("canary", canaries)
    data = {src: _bytes(b) for src, b in blobs.items()}
    if not any(data.values()):
        raise Blind("no data captured")
    for name, value in canaries.items():
        if not any(value.encode() in b for b in data.values()):
            raise Blind(f"canary {name!r} not found in the capture")
    return [
        Hit(name, form, src)
        for name, value in needles.items()
        for form, variants in _variants(value).items()
        for src, b in data.items()
        if any(x in b for x in variants)
    ]
