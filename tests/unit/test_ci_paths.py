"""Every tracked file either triggers CI or is on a short, named list of files that need no CI.

The workflow runs only on pushes that touch its paths. A new directory that is on neither list would
ship without a single check, so this test fails until someone puts it on one of them.
"""

from __future__ import annotations

import fnmatch
import subprocess
from pathlib import Path

import yaml  # type: ignore[import-untyped]  # PyYAML arrives with the langgraph extra that verify installs

ROOT = Path(__file__).resolve().parents[2]

# Files whose change cannot alter what CI checks: docs, licence text, repo chores, other workflows.
NO_CI = (
    "*.md",
    "docs/**",
    "LICENSE",
    ".gitignore",
    ".github/CODEOWNERS",
    ".github/dependabot.yml",
    ".github/ISSUE_TEMPLATE/**",
    ".github/workflows/workflow-lint.yml",
    ".github/workflows/secrets.yml",
    ".github/workflows/audit.yml",
)


def matches(path: str, pattern: str) -> bool:
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return fnmatch.fnmatchcase(path, pattern)


def ci_paths() -> list[str]:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    return list(wf[True]["push"]["paths"])  # YAML reads the key "on" as True


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True)
    return out.stdout.splitlines()


def test_matcher_follows_the_github_paths_rules_we_use() -> None:
    assert matches("src/a/b.py", "src/**")
    assert not matches("srcx/a.py", "src/**")
    assert matches("Makefile", "Makefile")
    assert not matches("Makefile.bak", "Makefile")
    assert matches("README.md", "*.md")


def test_every_tracked_file_runs_ci_or_is_named_as_needing_none() -> None:
    allow, files = ci_paths(), tracked()
    assert files, "git ls-files returned nothing"
    uncovered = [f for f in files if not any(matches(f, p) for p in (*allow, *NO_CI))]
    assert uncovered == []


def test_no_ci_list_has_no_stale_entries_and_never_hides_code() -> None:
    files = tracked()
    stale = [p for p in NO_CI if not any(matches(f, p) for f in files)]
    assert stale == []
    hidden = [
        f
        for f in files
        if f.endswith((".py", ".sh", ".lua", ".toml", ".yaml", ".xml")) and any(matches(f, p) for p in NO_CI)
    ]
    assert hidden == []


def test_ci_fails_on_a_stale_lock_and_does_not_float_the_runner_image() -> None:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert wf["env"]["UV_LOCKED"] == "1"
    runners = {job["runs-on"] for job in wf["jobs"].values()}
    assert runners == {"ubuntu-24.04"}


def _workflow(name: str) -> dict[object, object]:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
    assert isinstance(wf, dict)
    return wf


def test_the_secret_scan_runs_on_every_push_not_only_on_code_paths() -> None:
    wf = _workflow("secrets.yml")
    push = wf[True]["push"]  # type: ignore[index]
    assert push["branches"] == ["main"]
    assert "paths" not in push and "paths-ignore" not in push  # a key pasted into docs/** is scanned too


def test_the_secret_scan_reads_all_history_with_a_pinned_binary_and_least_permissions() -> None:
    wf = _workflow("secrets.yml")
    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    assert isinstance(jobs, dict) and len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["runs-on"] == "ubuntu-24.04"
    steps = job["steps"]
    checkout = next(s for s in steps if "actions/checkout" in s.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0 and checkout["with"]["persist-credentials"] is False
    runs = " ".join(s.get("run", "") for s in steps)
    assert "gitleaks git" in runs and "gitleaks dir" in runs
    assert "sha256sum -c" in runs  # the downloaded binary is checked against a pinned hash


def test_ci_yml_no_longer_carries_the_secret_scan() -> None:
    assert "secrets" not in _workflow("ci.yml")["jobs"]  # type: ignore[operator]
