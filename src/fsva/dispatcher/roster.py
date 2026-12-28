"""The worker roster: the operator's list of workers, each with the sha256 of its key.

The file is written by scripts/init_env.sh and read once at start. It never holds a key, only its hash.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fsva.dispatcher.registry import MAX_WORKER_CAPACITY

_SHA256 = re.compile(r"[0-9a-f]{64}")
NOT_A_FILE = "roster is not a file: run scripts/init_env.sh"


class RosterError(ValueError):
    pass


@dataclass(frozen=True)
class RosterEntry:
    worker_id: str
    key_sha256: str
    address: str
    agents: tuple[str, ...]
    max_capacity: int


def _entry(raw: Any) -> RosterEntry:
    if not isinstance(raw, dict):
        raise RosterError("roster entry is not an object")
    worker_id, address, agents = raw.get("worker_id"), raw.get("address"), raw.get("agents")
    digest, cap = raw.get("key_sha256"), raw.get("max_capacity")
    if not isinstance(worker_id, str) or not worker_id:
        raise RosterError("roster entry needs a worker_id")
    if not isinstance(address, str) or not address:
        raise RosterError(f"roster entry {worker_id}: needs an address")
    if not isinstance(agents, list) or not all(isinstance(a, str) for a in agents):
        raise RosterError(f"roster entry {worker_id}: agents must be a list of names")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise RosterError(
            f"roster entry {worker_id}: key_sha256 must be 64 lowercase hex digits (a hash, not the key)"
        )
    if type(cap) is not int or not 0 <= cap <= MAX_WORKER_CAPACITY:
        raise RosterError(
            f"roster entry {worker_id}: max_capacity must be an integer 0 to {MAX_WORKER_CAPACITY}"
        )
    return RosterEntry(worker_id, digest, address, tuple(agents), cap)


class Roster:
    def __init__(self, entries: Sequence[RosterEntry]):
        if not entries:
            raise RosterError("roster is empty")
        ids = [e.worker_id for e in entries]
        if len(set(ids)) != len(ids):
            raise RosterError("roster has a duplicate worker_id")
        hashes = [e.key_sha256 for e in entries]
        if len(set(hashes)) != len(hashes):
            raise RosterError("roster has a duplicate key")
        self.entries = tuple(entries)

    @classmethod
    def from_file(cls, path: Path | str) -> Roster:
        p = Path(path)
        if not p.is_file():
            raise RosterError(NOT_A_FILE)
        try:
            data = json.loads(p.read_text())
            raw = data["workers"]
        except (ValueError, KeyError, TypeError) as e:
            raise RosterError("roster is not valid JSON with a workers list") from e
        if not isinstance(raw, list):
            raise RosterError("roster is not valid JSON with a workers list")
        return cls([_entry(r) for r in raw])

    def match(self, key: str) -> RosterEntry | None:
        """The entry this key belongs to, or None. Every entry is compared, so timing does not show which."""
        digest = hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest().encode()
        found: RosterEntry | None = None
        for e in self.entries:
            if hmac.compare_digest(digest, e.key_sha256.encode()):
                found = e
        return found
