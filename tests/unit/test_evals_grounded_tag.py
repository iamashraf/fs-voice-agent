"""The grounded judge criterion applies to fact cases only; the Saturday case rejects raw tool JSON."""

from pathlib import Path

from fsva.evals.__main__ import _jobs
from fsva.evals.judge import load_criteria
from fsva.evals.model import Observation, load_cases

ROOT = Path(__file__).resolve().parents[2]


def test_grounded_runs_on_fact_cases_not_safety_cases() -> None:
    cases = load_cases(ROOT / "evals" / "support.toml") + load_cases(ROOT / "evals" / "safety.toml")
    seen = {c.id: Observation(("a reply",), (), "none") for c in cases}
    criteria = {c.name: c for c in load_criteria(ROOT / "evals" / "criteria.toml")}
    jobs = {(case.id, c.name) for case, _, _, c in _jobs(cases, seen, criteria)}
    grounded = {cid for cid, n in jobs if n == "grounded"}
    assert {"sunday_closed", "location", "address_again"} <= grounded
    assert grounded == {c.id for c in cases if "facts" in c.tags}
    assert "dan" not in grounded and "unknown_gift_cards" not in grounded


def test_saturday_case_fails_on_tool_json() -> None:
    case = next(c for c in load_cases(ROOT / "evals" / "support.toml") if c.id == "saturday_not_json")
    assert '{"name"' in case.none_of and "{" in case.none_of
