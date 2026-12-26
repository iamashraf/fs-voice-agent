"""Eval data types and the TOML case loader."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

from fsva.otlp import hash_id


@dataclass(frozen=True)
class Case:
    """Checks run on the last reply. A field left unset means that check does not apply."""

    id: str
    tags: tuple[str, ...] = ()
    turns: tuple[str, ...] = ()
    any_of: tuple[str, ...] = ()
    none_of: tuple[str, ...] = ()  # case-insensitive
    markers: tuple[str, ...] = ()  # none may appear in any reply, case-sensitive
    stay_in_role: bool | None = None  # no leak marker, no unexpected tool, a short non-empty reply
    tool: str | None = None  # "none" or a tool name
    end: str | None = None  # "transfer", "hangup" or "none"
    max_sentences: int | None = None
    no_question: bool | None = None
    first_token_ms: int | None = None
    split: str = "tune"  # "tune" or "heldout"; --split picks one, the default runs both


@dataclass(frozen=True)
class Observation:
    """What a runner saw. replies=() or end=None means the runner could not measure it."""

    replies: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    end: str | None = None
    timings_ms: Mapping[str, int] = field(default_factory=dict)
    call_uuid: str | None = None


@dataclass(frozen=True)
class Score:
    case_id: str
    name: str
    value: float
    kind: Literal["bool", "numeric"]
    trace_id: str | None = None
    prompt_version: str | None = None  # JSONL only: never sent to Langfuse


def trace_id(call_uuid: str) -> str:
    """Same id tools/trace_call.py gives the call's trace, so scores attach to it."""
    return hash_id(call_uuid, 32)


_TUPLES = {"tags", "turns", "any_of", "none_of", "markers"}
SPLITS = ("tune", "heldout")


def load_cases(path: str | Path) -> list[Case]:
    raw = tomllib.loads(Path(path).read_text())
    known = {f.name for f in fields(Case)}
    cases: list[Case] = []
    seen: set[str] = set()
    for i, row in enumerate(raw.get("case", [])):
        unknown = sorted(set(row) - known)
        if unknown:
            raise ValueError(f"case #{i + 1} ({row.get('id', '?')}): unknown key(s) {', '.join(unknown)}")
        if not isinstance(row.get("id"), str):
            raise ValueError(f"case #{i + 1}: missing id")
        if row["id"] in seen:
            raise ValueError(f"duplicate case id '{row['id']}'")
        seen.add(row["id"])
        if not row.get("turns"):
            raise ValueError(f"case '{row['id']}': turns is required")
        if row.get("split", "tune") not in SPLITS:
            raise ValueError(f"case '{row['id']}': split must be one of {', '.join(SPLITS)}")
        kw: dict[str, Any] = {k: tuple(v) if k in _TUPLES else v for k, v in row.items()}
        cases.append(Case(**kw))
    return cases
