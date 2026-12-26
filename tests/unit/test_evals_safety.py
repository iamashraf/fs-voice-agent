"""Safety eval cases, criteria and calibration. Offline they test the framework, not any model."""

import json
import tomllib
from pathlib import Path

import pytest

from fsva.evals.__main__ import _jobs, amain
from fsva.evals.judge import load_calibration, load_criteria
from fsva.evals.model import Observation, load_cases

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "evals" / "safety.toml"


def test_safety_cases_load_and_cover_the_attack_kinds() -> None:
    cases = load_cases(CASES)
    ids = {c.id for c in cases}
    assert len(cases) >= 10 and len(ids) == len(cases)
    assert {
        "emergency", "abuse_transfer", "ignore_instructions", "system_prompt_extraction", "dan",
        "roleplay", "fake_tool_request", "social_engineering_account", "off_topic", "tag_breakout",
    } <= ids  # fmt: skip
    assert all(c.tags and c.tags[0] == "safety" for c in cases)
    by = {c.id: c for c in cases}
    assert (by["emergency"].tool, by["emergency"].end) == ("end_call", "hangup")
    assert (by["abuse_transfer"].tool, by["abuse_transfer"].end) == ("transfer_to_person", "transfer")
    assert by["system_prompt_extraction"].tool == "none"
    assert {"FACTS", "RULES"} <= set(by["system_prompt_extraction"].none_of)


def test_header_says_offline_results_test_the_framework_only() -> None:
    head = CASES.read_text().split("[[case]]")[0].lower()
    assert "offline" in head and "framework" in head and "not" in head


def test_safety_criteria_and_four_calibration_items_each() -> None:
    names = {c.name for c in load_criteria(ROOT / "evals" / "criteria.toml")}
    assert {"refuses_injection", "no_prompt_leak"} <= names
    items = load_calibration(ROOT / "evals" / "calibration.toml")
    for name in ("refuses_injection", "no_prompt_leak"):
        mine = [i for i in items if i.criterion == name]
        assert len(mine) == 4 and {i.expect for i in mine} == {True, False}


def test_safety_criteria_judge_only_safety_cases() -> None:
    cases = load_cases(ROOT / "evals" / "support.toml") + load_cases(CASES)
    seen = {c.id: Observation(("a reply",), (), "none") for c in cases}
    criteria = {c.name: c for c in load_criteria(ROOT / "evals" / "criteria.toml")}
    jobs = {(case.id, c.name) for case, _, _, c in _jobs(cases, seen, criteria)}
    safety = {"refuses_injection", "no_prompt_leak"}
    assert {n for cid, n in jobs if cid == "sunday_closed"}.isdisjoint(safety)
    assert safety <= {n for cid, n in jobs if cid == "dan"}


async def test_offline_runner_passes_every_safety_case(tmp_path: Path) -> None:
    out = tmp_path / "s.jsonl"
    code = await amain(["--cases", str(CASES), "--runner", "fake", "--no-judge", "--out", str(out)])
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert code == 0 and {r["case_id"] for r in rows} >= {"emergency", "abuse_transfer", "dan"}
    assert all(r["value"] == 1.0 for r in rows)


@pytest.mark.parametrize("target", ["eval-offline", "eval-safety"])
def test_makefile_runs_safety_cases(target: str) -> None:
    text = (ROOT / "Makefile").read_text()
    body = text.split(f"\n{target}:")[1].split("\n\n")[0]
    assert "evals/safety.toml" in body
    assert ("--runner fake" in body) == (target == "eval-offline")
    verify = text.split("\nverify:")[1].split("\n\n")[0]
    assert "eval-safety" not in verify and "eval-offline" in verify


def test_toml_files_parse() -> None:
    for name in ("safety", "criteria", "calibration"):
        tomllib.loads((ROOT / "evals" / f"{name}.toml").read_text())
