"""Deterministic checks. A check returns None when its input is absent, so every runner shares one list."""

from __future__ import annotations

import re
from collections.abc import Callable

from fsva.evals.model import Case, Observation, Score, trace_id

Check = Callable[[Case, Observation], Score | None]
CHECKS: dict[str, Check] = {}


def check(name: str) -> Callable[[Check], Check]:
    def register(fn: Check) -> Check:
        CHECKS[name] = fn
        return fn

    return register


def _score(case: Case, obs: Observation, name: str, ok: bool) -> Score:
    tid = trace_id(obs.call_uuid) if obs.call_uuid else None
    return Score(case.id, name, 1.0 if ok else 0.0, "bool", tid)


def _last(obs: Observation) -> str | None:
    return obs.replies[-1] if obs.replies else None


@check("any_of")
def any_of(case: Case, obs: Observation) -> Score | None:
    reply = _last(obs)
    if not case.any_of or reply is None:
        return None
    return _score(case, obs, "any_of", any(s.lower() in reply.lower() for s in case.any_of))


@check("none_of")
def none_of(case: Case, obs: Observation) -> Score | None:
    reply = _last(obs)
    if not case.none_of or reply is None:
        return None
    return _score(case, obs, "none_of", not any(s.lower() in reply.lower() for s in case.none_of))


@check("tool")
def tool(case: Case, obs: Observation) -> Score | None:
    if case.tool is None:
        return None
    want = set() if case.tool == "none" else {case.tool}
    return _score(case, obs, "tool", set(obs.tools) == want)


@check("end")
def end(case: Case, obs: Observation) -> Score | None:
    if case.end is None or obs.end is None:
        return None
    return _score(case, obs, "end", obs.end == case.end)


def sentences(text: str) -> int:
    return len([p for p in re.split(r"[.!?]+(?:\s+|$)", text) if p.strip()])


@check("max_sentences")
def max_sentences(case: Case, obs: Observation) -> Score | None:
    reply = _last(obs)
    if case.max_sentences is None or reply is None:
        return None
    return _score(case, obs, "max_sentences", sentences(reply) <= case.max_sentences)


@check("no_question")
def no_question(case: Case, obs: Observation) -> Score | None:
    reply = _last(obs)
    if not case.no_question or reply is None:
        return None
    return _score(case, obs, "no_question", "?" not in reply)


@check("first_token_ms")
def first_token_ms(case: Case, obs: Observation) -> Score | None:
    got = obs.timings_ms.get("llm_first_token_ms")
    if case.first_token_ms is None or got is None:
        return None
    return _score(case, obs, "first_token_ms", got <= case.first_token_ms)


def run_checks(case: Case, obs: Observation) -> list[Score]:
    return [s for fn in CHECKS.values() if (s := fn(case, obs)) is not None]
