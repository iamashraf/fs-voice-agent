"""Model files fetched by a pinned revision and checked against pinned sha256 values before anything loads them.

A revision is a commit, so the files cannot change under the same name. The hash check is the second lock: it
also catches a poisoned cache or a swapped file in a volume. The check fails closed.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class WeightsError(RuntimeError):
    """The model directory does not match the pins. Nothing was loaded."""


@dataclass(frozen=True)
class Pin:
    repo: str
    revision: str  # a commit sha
    sha256: Mapping[str, str]  # file name -> sha256 of the files the model loads


# Systran/faster-whisper-base.en at this commit. Hashes computed from a download of that revision, and
# model.bin also matches the LFS object id the Hub lists for it.
WHISPER_PINS: dict[str, Pin] = {
    "base.en": Pin(
        "Systran/faster-whisper-base.en",
        "3d3d5dee26484f91867d81cb899cfcf72b96be6c",
        {
            "config.json": "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb",  # gitleaks:allow  public sha256 of a model file, not a key
            "model.bin": "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef",  # gitleaks:allow  public sha256 of a model file, not a key
            "tokenizer.json": "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",  # gitleaks:allow  public sha256 of a model file, not a key
            "vocabulary.txt": "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",  # gitleaks:allow  public sha256 of a model file, not a key
        },
    ),
}


def verify_weights(model_dir: Path, pinned: Mapping[str, str]) -> None:
    """Every pinned file must exist as a plain file with the pinned sha256, and the directory holds no link."""
    if not pinned:
        raise WeightsError("no checksums are pinned")
    if not model_dir.is_dir():
        raise WeightsError("model directory does not exist")
    for root, dirs, files in os.walk(model_dir):  # a link could point at a file with the right bytes
        for n in dirs + files:
            if (Path(root) / n).is_symlink():
                raise WeightsError(f"{n}: links are not allowed in the model directory")
    for name, want in pinned.items():
        path = model_dir / name
        if not path.is_file():
            raise WeightsError(f"{name}: missing from the model directory")
        with path.open("rb") as f:
            got = hashlib.file_digest(f, "sha256").hexdigest()
        if got != want:
            raise WeightsError(
                f"{name}: sha256 {got[:12]}... does not match the pinned {want[:12]}... "
                f"The bad file stays on disk: delete the directory {model_dir} and restart to download it again"
            )


def snapshot(repo: str, revision: str, files: list[str]) -> Path:
    from huggingface_hub import snapshot_download  # arrives with faster-whisper (the local extra)

    # local_dir gives plain files. The Hub cache layout is symlinks into blobs/, which verify_weights refuses.
    hf_home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    target = hf_home / "fsva-pinned" / repo.replace("/", "--") / revision
    return Path(snapshot_download(repo_id=repo, revision=revision, allow_patterns=files, local_dir=target))


def whisper_dir(model: str) -> str:
    """The checked local directory for a Whisper model name. A name with no pin is refused."""
    pin = WHISPER_PINS.get(model)
    if pin is None:
        raise WeightsError(f"{model}: no pin in WHISPER_PINS, add its revision and sha256 values first")
    path = snapshot(pin.repo, pin.revision, sorted(pin.sha256))
    verify_weights(path, pin.sha256)
    return str(path)
