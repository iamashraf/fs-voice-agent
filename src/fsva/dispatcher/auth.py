"""Shared by the dispatcher and the worker: the control key header and a safe secret compare."""

from __future__ import annotations

import hmac

KEY_HEADER = "X-Fsva-Key"


def same_secret(a: str, b: str) -> bool:
    """Constant-time compare that is False, never an error, for non-ASCII or invalid-byte headers."""
    try:
        return hmac.compare_digest(a.encode("utf-8", "surrogateescape"), b.encode("utf-8", "surrogateescape"))
    except (UnicodeError, TypeError):
        return False
