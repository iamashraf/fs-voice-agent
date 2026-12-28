"""The Whisper model is fetched by a pinned revision and checked against pinned sha256 values before it loads."""

from __future__ import annotations

import hashlib
import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from fsva.providers import local, pinned


def _model_dir(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    d = tmp_path / "model"
    d.mkdir()
    pins = {}
    for name, body in {"model.bin": b"weights", "config.json": b"{}", "vocabulary.txt": b"a\nb\n"}.items():
        (d / name).write_bytes(body)
        pins[name] = hashlib.sha256(body).hexdigest()
    return d, pins


def test_the_pinned_table_names_a_commit_and_a_sha256_for_each_file() -> None:
    assert set(pinned.WHISPER_PINS) >= {"base.en"}
    for pin in pinned.WHISPER_PINS.values():
        assert re.fullmatch(r"[0-9a-f]{40}", pin.revision)  # a commit, not a branch or tag that can move
        assert "model.bin" in pin.sha256
        assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in pin.sha256.values())


def test_an_untouched_model_directory_passes(tmp_path: Path) -> None:
    d, pins = _model_dir(tmp_path)
    pinned.verify_weights(d, pins)


@pytest.mark.parametrize("victim", ["model.bin", "config.json", "vocabulary.txt"])
def test_one_changed_byte_in_any_pinned_file_is_refused(tmp_path: Path, victim: str) -> None:
    d, pins = _model_dir(tmp_path)
    p = d / victim
    p.write_bytes(p.read_bytes() + b"x")
    with pytest.raises(pinned.WeightsError, match=re.escape(victim)):
        pinned.verify_weights(d, pins)


def test_a_missing_file_or_a_link_in_place_of_one_is_refused(tmp_path: Path) -> None:
    d, pins = _model_dir(tmp_path)
    (d / "config.json").unlink()
    with pytest.raises(pinned.WeightsError, match=r"config\.json"):
        pinned.verify_weights(d, pins)
    other = tmp_path / "other.json"
    other.write_bytes(b"{}")  # same bytes, so the hash would match: only the link check can refuse it
    (d / "config.json").symlink_to(other)
    with pytest.raises(pinned.WeightsError, match="link"):
        pinned.verify_weights(d, pins)


def test_an_empty_pin_list_is_refused_rather_than_passing_everything(tmp_path: Path) -> None:
    with pytest.raises(pinned.WeightsError):
        pinned.verify_weights(tmp_path, {})


def _fake_faster_whisper(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    loaded: list[str] = []

    class WhisperModel:
        def __init__(self, path: str, **kw: Any) -> None:
            loaded.append(path)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    local._whisper.cache_clear()
    return loaded


def test_the_loader_downloads_the_pinned_revision_and_loads_from_the_checked_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d, pins = _model_dir(tmp_path)
    monkeypatch.setitem(pinned.WHISPER_PINS, "base.en", pinned.Pin("org/repo", "a" * 40, pins))
    asked: list[tuple[str, str]] = []

    def snapshot(repo: str, rev: str, files: list[str]) -> Path:
        asked.append((repo, rev))
        return d

    monkeypatch.setattr(pinned, "snapshot", snapshot)
    loaded = _fake_faster_whisper(monkeypatch)
    local._whisper("base.en", "cpu", "int8", 1)
    assert asked == [("org/repo", "a" * 40)] and loaded == [str(d)]


def test_a_tampered_download_never_reaches_the_model_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d, pins = _model_dir(tmp_path)
    (d / "model.bin").write_bytes(b"swapped weights")
    monkeypatch.setitem(pinned.WHISPER_PINS, "base.en", pinned.Pin("org/repo", "a" * 40, pins))
    monkeypatch.setattr(pinned, "snapshot", lambda repo, rev, files: d)
    loaded = _fake_faster_whisper(monkeypatch)
    with pytest.raises(pinned.WeightsError, match=r"model\.bin"):
        local._whisper("base.en", "cpu", "int8", 1)
    assert loaded == []


def test_a_model_name_with_no_pin_is_refused_not_downloaded_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded = _fake_faster_whisper(monkeypatch)
    with pytest.raises(pinned.WeightsError, match="no pin"):
        local._whisper("large-v3", "cpu", "int8", 1)
    assert loaded == []


def test_the_hub_cache_layout_of_symlinks_is_refused_so_the_download_must_land_in_a_plain_directory(
    tmp_path: Path,
) -> None:
    blobs, snap = tmp_path / "blobs", tmp_path / "snapshots" / ("a" * 40)
    blobs.mkdir()
    snap.mkdir(parents=True)
    pins = {}
    for name, body in {"model.bin": b"weights", "config.json": b"{}"}.items():
        (blobs / name).write_bytes(body)
        (snap / name).symlink_to(blobs / name)  # what snapshot_download leaves without local_dir
        pins[name] = hashlib.sha256(body).hexdigest()
    with pytest.raises(pinned.WeightsError, match="link"):
        pinned.verify_weights(snap, pins)


def test_snapshot_downloads_into_a_plain_directory_named_by_repo_and_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def snapshot_download(**kw: Any) -> str:
        seen.update(kw)
        return str(kw["local_dir"])

    monkeypatch.setitem(
        sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=snapshot_download)
    )
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    out = pinned.snapshot("org/repo", "a" * 40, ["model.bin"])
    assert (
        seen["repo_id"] == "org/repo"
        and seen["revision"] == "a" * 40
        and seen["allow_patterns"] == ["model.bin"]
    )
    assert out == tmp_path / "fsva-pinned" / "org--repo" / ("a" * 40) and seen["local_dir"] == out


def test_a_failed_check_tells_the_operator_to_delete_the_directory_because_the_bad_file_stays(
    tmp_path: Path,
) -> None:
    d, pins = _model_dir(tmp_path)
    (d / "model.bin").write_bytes(b"swapped")
    with pytest.raises(pinned.WeightsError, match=r"delete .*directory") as e:
        pinned.verify_weights(d, pins)
    assert str(d) in str(e.value)
