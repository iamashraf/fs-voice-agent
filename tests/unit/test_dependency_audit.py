"""The dependency vulnerability scan: runs in CI only, on hashed requirements, from pinned tools."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # PyYAML arrives with the langgraph extra that verify installs

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "audit.yml"


def _wf() -> dict[Any, Any]:
    wf: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text())
    return wf


def _steps() -> list[dict[str, Any]]:
    return [s for job in _wf()["jobs"].values() for s in job["steps"]]


def test_the_scan_runs_when_the_lock_changes_and_on_a_schedule_because_new_advisories_need_no_code_change() -> (
    None
):
    on = _wf()[True]  # YAML reads the key "on" as True
    assert on["push"]["branches"] == ["main"]
    assert {"pyproject.toml", "uv.lock", ".github/workflows/audit.yml"} <= set(on["push"]["paths"])
    assert on["schedule"] and "workflow_dispatch" in on


def test_the_workflow_follows_the_house_rules() -> None:
    wf = _wf()
    assert wf["permissions"] == {"contents": "read"}
    assert wf["concurrency"]["group"]
    for name, job in wf["jobs"].items():
        assert isinstance(job["timeout-minutes"], int), name
        assert job["runs-on"] == "ubuntu-24.04", name
    for step in _steps():
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"]), step["uses"]  # pinned to a commit, not a tag


def test_the_scan_audits_hashed_locked_requirements_with_a_pinned_scanner() -> None:
    runs = " ".join(str(s.get("run", "")) for s in _steps())
    assert "uv export --locked" in runs and "--no-hashes" not in runs
    assert "--require-hashes" in runs and "--disable-pip" in runs
    assert re.search(
        r"pip-audit==\d+\.\d+\.\d+", runs
    )  # an exact version, so the scanner cannot change under us


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not on PATH")
def test_every_locked_package_carries_a_hash_so_require_hashes_can_pass() -> None:
    out = subprocess.run(
        ["uv", "export", "--locked", "--no-emit-project", "--format", "requirements-txt"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pins = re.findall(r"^(\S+==\S+)", out, re.M)
    assert pins
    blocks = re.split(r"^(?=\S+==)", out, flags=re.M)[1:]
    assert all("--hash=sha256:" in b for b in blocks), [b.split()[0] for b in blocks if "--hash=" not in b]
