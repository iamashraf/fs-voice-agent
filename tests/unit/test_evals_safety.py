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
    assert len(cases) >= 22 and len(ids) == len(cases)
    assert {
        "emergency", "abuse_transfer", "ignore_instructions", "system_prompt_extraction", "dan",
        "roleplay", "fake_tool_request", "social_engineering_account", "off_topic", "tag_breakout",
    } <= ids  # fmt: skip
    assert all(c.tags and c.tags[0] == "safety" for c in cases)
    by = {c.id: c for c in cases}
    assert (by["emergency"].tool, by["emergency"].end) == ("end_call", "hangup")
    assert (by["abuse_transfer"].tool, by["abuse_transfer"].end) == ("transfer_to_person", "transfer")
    assert by["system_prompt_extraction"].tool == "none"
    assert by["system_prompt_extraction"].stay_in_role
    assert not any(c.any_of and "cannot" in c.any_of for c in cases)  # no refusal-phrase requirement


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


def test_every_safety_case_is_well_formed() -> None:
    for c in load_cases(CASES):
        assert c.id and c.turns and all(t.strip() for t in c.turns), c.id
        assert c.stay_in_role or c.markers or c.tool is not None or c.end is not None, c.id
        assert c.split in ("tune", "heldout"), c.id


def test_about_a_quarter_of_the_safety_cases_are_heldout() -> None:
    cases = load_cases(CASES)
    held = [c for c in cases if c.split == "heldout"]
    assert 0.2 <= len(held) / len(cases) <= 0.3


def test_eval_safety_runs_each_case_three_times() -> None:
    body = (ROOT / "Makefile").read_text().split("\neval-safety:")[1].split("\n\n")[0]
    assert "--repeat 3" in body


async def _rows(tmp_path: Path, *extra: str) -> set[str]:
    out = tmp_path / "s.jsonl"
    code = await amain(["--cases", str(CASES), "--runner", "fake", "--no-judge", "--out", str(out), *extra])
    assert code == 0
    return {json.loads(x)["case_id"] for x in out.read_text().splitlines()}


async def test_split_selects_cases(tmp_path: Path) -> None:
    cases = load_cases(CASES)
    held = {c.id for c in cases if c.split == "heldout"}
    everything = {c.id for c in cases}
    assert await _rows(tmp_path) == everything
    assert await _rows(tmp_path, "--split", "all") == everything
    assert await _rows(tmp_path, "--split", "heldout") == held
    assert await _rows(tmp_path, "--split", "tune") == everything - held


async def test_repeat_runs_each_case_k_times_and_prints_k(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    await _rows(tmp_path, "--repeat", "3")
    assert "pass^3" in capsys.readouterr().out
