"""Structured JSON logs. One line per event; latency report reads the "turn" lines."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import traceback
from typing import Any

LOGGER = "fsva"


def log_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    line = json.dumps({"event": event, **fields}, default=str, separators=(",", ":"))
    logger.info(line, extra={"fsva_event": event, "fsva_fields": fields})  # extra: read by metrics.events


def failure(e: BaseException) -> dict[str, str]:
    """Log fields for a caught exception: type name and traceback frames only, never the message (it can carry URLs and headers)."""
    return {"error": type(e).__name__, "frames": "".join(traceback.format_tb(e.__traceback__))}


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGITS = re.compile(r"\d(?:[\s().-]{0,2}\d){6,}")  # 7+ digits, so phone numbers and long ids


def redact(text: str) -> str:
    """Mask emails and digit runs in a transcript before it is logged. Spoken-out digits ("five five five") pass."""
    return _DIGITS.sub("[number]", _EMAIL.sub("[email]", text))


class _JsonLine(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        if msg.startswith("{"):
            return f'{{"ts":{record.created:.3f},"level":"{record.levelname.lower()}",{msg[1:]}'
        out = {"ts": round(time.time(), 3), "level": record.levelname.lower(), "msg": msg}
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def setup_logging(path: str | None = None, level: int = logging.INFO) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if path:
        handlers.append(logging.FileHandler(path))
    for h in handlers:
        h.setFormatter(_JsonLine())
    root = logging.getLogger(LOGGER)
    root.handlers[:] = handlers
    root.setLevel(level)
    root.propagate = False
