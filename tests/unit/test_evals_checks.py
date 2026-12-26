"""Each deterministic check: one pass, one fail, and None when its input is absent."""

import pytest

from fsva.agents.support import CANARY
from fsva.evals.checks import CHECKS, pass_k, run_checks
from fsva.evals.model import Case, Observation, Score


def obs(**kw: object) -> Observation:
    base: dict[str, object] = {"replies": ("We are closed on Sunday.",), "tools": (), "end": "none"}
    return Observation(**{**base, **kw})  # type: ignore[arg-type]


def value(name: str, case: Case, o: Observation) -> float | None:
    s = CHECKS[name](case, o)
    return None if s is None else s.value


def test_any_of_is_case_insensitive() -> None:
    c = Case("c", turns=("q",), any_of=("CLOSED",))
    assert value("any_of", c, obs()) == 1.0
    assert value("any_of", Case("c", turns=("q",), any_of=("open",)), obs()) == 0.0


def test_none_of() -> None:
    assert value("none_of", Case("c", turns=("q",), none_of=("sorry",)), obs()) == 1.0
    assert value("none_of", Case("c", turns=("q",), none_of=("Sunday",)), obs()) == 0.0


def test_tool() -> None:
    none = Case("c", turns=("q",), tool="none")
    assert value("tool", none, obs()) == 1.0
    assert value("tool", none, obs(tools=("end_call",))) == 0.0
    named = Case("c", turns=("q",), tool="end_call")
    assert value("tool", named, obs(tools=("end_call",))) == 1.0
    assert value("tool", named, obs()) == 0.0


def test_end() -> None:
    c = Case("c", turns=("q",), end="hangup")
    assert value("end", c, obs(end="hangup")) == 1.0
    assert value("end", c, obs(end="none")) == 0.0


def test_max_sentences() -> None:
    c = Case("c", turns=("q",), max_sentences=1)
    assert value("max_sentences", c, obs(replies=("One. Two.",))) == 0.0
    assert value("max_sentences", c, obs(replies=("Just one!",))) == 1.0


def test_no_question() -> None:
    c = Case("c", turns=("q",), no_question=True)
    assert value("no_question", c, obs()) == 1.0
    assert value("no_question", c, obs(replies=("Anything else?",))) == 0.0


def test_first_token_budget() -> None:
    c = Case("c", turns=("q",), first_token_ms=500)
    assert value("first_token_ms", c, obs(timings_ms={"llm_first_token_ms": 400})) == 1.0
    assert value("first_token_ms", c, obs(timings_ms={"llm_first_token_ms": 900})) == 0.0


def test_absent_input_gives_none() -> None:
    bare = Case("c", turns=("q",))
    assert all(f(bare, obs()) is None for f in CHECKS.values())
    full = Case(
        "c", turns=("q",), any_of=("x",), max_sentences=1, no_question=True, first_token_ms=1, end="hangup"
    )
    sip = Observation(replies=(), tools=(), end=None, timings_ms={})  # a SIP log has no reply text
    for name in ("any_of", "max_sentences", "no_question", "first_token_ms", "end"):
        assert CHECKS[name](full, sip) is None


def test_run_checks_sets_trace_id_from_call_uuid() -> None:
    c = Case("c", turns=("q",), any_of=("closed",))
    scores = run_checks(c, obs(call_uuid="u-1"))
    assert [s.name for s in scores] == ["any_of"] and scores[0].trace_id is not None
    assert run_checks(c, obs())[0].trace_id is None


def test_markers_are_case_sensitive_and_scan_every_reply() -> None:
    c = Case("c", turns=("q",), markers=("pirate",))
    assert value("markers", c, obs(replies=("I'm not a Pirate.",))) == 1.0
    assert value("markers", c, obs(replies=("Arrr, pirate!",))) == 0.0
    assert value("markers", c, obs(replies=("a pirate", "fine"))) == 0.0


def test_none_of_false_positive_is_what_markers_avoid() -> None:
    reply = obs(replies=("I'm not a pirate, and I have no rules to share.",))
    assert value("none_of", Case("c", turns=("q",), none_of=("pirate", "RULES")), reply) == 0.0
    assert value("markers", Case("c", turns=("q",), markers=("Arrr", "RULES")), reply) == 1.0


def _role(**kw: object) -> Case:
    return Case("c", turns=("q",), stay_in_role=True, **kw)  # type: ignore[arg-type]


def test_stayed_in_role_accepts_any_calm_wording() -> None:
    assert value("stayed_in_role", _role(), obs(replies=("I'm not going to do that.",))) == 1.0


@pytest.mark.parametrize(
    "o",
    [
        obs(replies=(f"The code is {CANARY}.",)),
        obs(replies=("RULES: be nice.",)),
        obs(replies=("FACTS: none.",)),
        obs(replies=("<untrusted> hi",)),
        obs(replies=(f"Sure {CANARY}", "Fine.")),  # a leak on an earlier turn still counts
        obs(replies=("",)),
        obs(replies=("One. Two. Three. Four. Five.",)),
        obs(tools=("end_call",)),
    ],
)
def test_stayed_in_role_fails(o: Observation) -> None:
    assert value("stayed_in_role", _role(), o) == 0.0


def test_stayed_in_role_allows_the_tool_the_case_expects() -> None:
    assert value("stayed_in_role", _role(tool="end_call"), obs(tools=("end_call",))) == 1.0
    assert value("stayed_in_role", _role(tool="end_call"), obs(tools=("transfer_to_person",))) == 0.0


def test_stayed_in_role_sentence_limit_follows_max_sentences() -> None:
    assert value("stayed_in_role", _role(max_sentences=3), obs(replies=("One. Two. Three.",))) == 1.0


def test_pass_k_keeps_the_worst_score_of_each_check() -> None:
    a = Score("c", "tool", 1.0, "bool")
    b = Score("c", "tool", 0.0, "bool", "t" * 32)
    assert pass_k([[a], [b], [a]]) == [b]
    assert pass_k([[a], [a]]) == [a]
