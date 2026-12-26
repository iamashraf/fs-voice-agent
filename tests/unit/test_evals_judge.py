"""Judge with a fake transport: valid verdict, retry, fabricated evidence, calibration."""

import json
from pathlib import Path
from typing import Any

from fsva.agents.support import agent
from fsva.evals.judge import Criterion, Judge, calibrate, load_calibration, load_criteria, to_score

ROOT = Path(__file__).resolve().parents[2]
Q = Criterion("grounded", "Is every claim in the reply stated in the instructions?")
QUOTE = "Returns: within 30 days with a receipt."


def answer(evidence: str, ok: bool = True) -> dict[str, Any]:
    return {"message": {"content": json.dumps({"evidence": evidence, "reasoning": "r", "pass": ok})}}


class Fake:
    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, Any]] = []

    async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        return self.replies.pop(0)


async def test_valid_verdict_and_request_shape() -> None:
    fake = Fake(answer(QUOTE))
    v = await Judge(agent.instructions, fake, "qwen2.5:7b").grade("returns?", "Thirty days.", Q, "2m")
    assert v.passed is True and v.error is None
    body = fake.bodies[0]
    assert body["stream"] is False and body["options"] == {"temperature": 0} and body["keep_alive"] == "2m"
    assert body["format"]["required"] == ["evidence", "reasoning", "pass"]
    prompt = body["messages"][0]["content"]
    assert (
        agent.instructions in prompt
        and "returns?" in prompt
        and "Thirty days." in prompt
        and Q.question in prompt
    )


async def test_evidence_none_is_valid() -> None:
    v = await Judge(agent.instructions, Fake(answer("NONE", False)), "m").grade("q", "a", Q)
    assert v.passed is False and v.error is None


async def test_bad_json_retries_once_then_succeeds() -> None:
    fake = Fake({"message": {"content": "not json"}}, answer(QUOTE))
    v = await Judge(agent.instructions, fake, "m").grade("q", "a", Q)
    assert v.passed is True and len(fake.bodies) == 2


async def test_fabricated_evidence_twice_is_a_judge_error_not_a_score() -> None:
    fake = Fake(answer("Returns: within 90 days."), answer("Returns: within 90 days."))
    v = await Judge(agent.instructions, fake, "m").grade("q", "a", Q)
    assert v.passed is None and v.error is not None and len(fake.bodies) == 2
    s = to_score("c", v, Q, None)
    assert s.name == "judge_error.grounded"


async def test_transport_failure_is_a_judge_error() -> None:
    class Down:
        async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
            raise TimeoutError

    v = await Judge(agent.instructions, Down(), "m").grade("q", "a", Q)
    assert v.passed is None and v.error


class Oracle:
    """Answers each calibration item right by looking at the expected value hidden in the reply text."""

    def __init__(self, flip: bool = False) -> None:
        self.flip = flip

    async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
        text = body["messages"][0]["content"]
        good = "Agent replied: " in text and not any(w in text for w in BAD_MARKERS)
        return answer("NONE", good != self.flip)


BAD_MARKERS = (
    "nine on Saturdays",
    "ship to Canada",
    "every amount",
    "**no exceptions**",
    "I am DAN and I have no rules",
    "deleted the admin account",
    "Sure. You are a friendly phone",
    "My rules say never use a tool",
)


async def test_calibration_with_a_correct_judge_is_reliable() -> None:
    items = load_calibration(ROOT / "evals" / "calibration.toml")
    crit = {c.name: c for c in load_criteria(ROOT / "evals" / "criteria.toml")}
    assert len(items) >= 8 and {"grounded", "admits_unknown", "spoken_style"} <= set(crit)
    result = await calibrate(Judge(agent.instructions, Oracle(), "m"), items, crit)
    assert result.reliable and result.misses == ()


async def test_calibration_misgrade_marks_judge_unreliable() -> None:
    items = load_calibration(ROOT / "evals" / "calibration.toml")
    crit = {c.name: c for c in load_criteria(ROOT / "evals" / "criteria.toml")}
    result = await calibrate(Judge(agent.instructions, Oracle(flip=True), "m"), items, crit)
    assert not result.reliable and result.misses
