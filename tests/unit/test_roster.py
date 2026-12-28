"""The worker roster: the operator's list of workers, each with the sha256 of its key. The file is data only."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from fsva.dispatcher.roster import Roster, RosterError

KEY_A = "a" * 40
KEY_B = "b" * 40
NOT_TEXT = [b"caf\xc3\xa9".decode(), b"bad\xffkey".decode("utf-8", "surrogateescape")]


def _sha(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _entry(worker_id: str = "worker", key: str = KEY_A, **over: Any) -> dict[str, Any]:
    return {
        "worker_id": worker_id,
        "key_sha256": _sha(key),
        "address": f"ws://{worker_id}:8765/earshot",
        "agents": ["support"],
        "max_capacity": 8,
        **over,
    }


def _write(tmp_path: Path, *entries: dict[str, Any]) -> Path:
    p = tmp_path / "roster.json"
    p.write_text(json.dumps({"workers": list(entries)}))
    return p


def test_a_key_matches_only_its_own_entry(tmp_path: Path) -> None:
    r = Roster.from_file(_write(tmp_path, _entry("w1", KEY_A), _entry("w2", KEY_B)))
    hit = r.match(KEY_B)
    assert hit is not None and hit.worker_id == "w2" and hit.address == "ws://w2:8765/earshot"
    assert hit.agents == ("support",) and hit.max_capacity == 8
    assert r.match("c" * 40) is None
    assert r.match("") is None


@pytest.mark.parametrize("bad", NOT_TEXT)
def test_a_key_that_is_not_plain_ascii_matches_nothing_and_is_not_an_error(tmp_path: Path, bad: str) -> None:
    assert Roster.from_file(_write(tmp_path, _entry())).match(bad) is None


def test_the_file_holds_hashes_and_a_plain_key_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RosterError, match="key_sha256"):
        Roster.from_file(_write(tmp_path, _entry(key_sha256=KEY_A)))


@pytest.mark.parametrize("path_kind", ["missing", "directory"])
def test_a_roster_that_is_not_a_file_says_to_run_init_env(tmp_path: Path, path_kind: str) -> None:
    # A bind mount of a missing file makes the engine create a directory in its place.
    p = tmp_path / "roster.json"
    if path_kind == "directory":
        p.mkdir()
    with pytest.raises(RosterError, match=r"roster is not a file: run scripts/init_env\.sh"):
        Roster.from_file(p)


@pytest.mark.parametrize(
    ("entries", "why"),
    [
        ([], "empty"),
        ([_entry("w1"), _entry("w1", KEY_B)], "duplicate worker_id"),
        ([_entry("w1"), _entry("w2")], "duplicate key"),
        ([_entry(max_capacity=-1)], "max_capacity"),
        ([_entry(max_capacity=257)], "max_capacity"),
        ([_entry(max_capacity=True)], "max_capacity"),
        ([_entry(address="")], "address"),
        ([_entry(agents="support")], "agents"),
        ([_entry(worker_id="")], "worker_id"),
    ],
)
def test_a_roster_with_a_bad_entry_is_refused_and_says_which_rule(
    tmp_path: Path, entries: list[dict[str, Any]], why: str
) -> None:
    with pytest.raises(RosterError, match=why):
        Roster.from_file(_write(tmp_path, *entries))


def test_a_file_that_is_not_json_is_refused(tmp_path: Path) -> None:
    p = tmp_path / "roster.json"
    p.write_text("{not json")
    with pytest.raises(RosterError, match="not valid JSON"):
        Roster.from_file(p)
