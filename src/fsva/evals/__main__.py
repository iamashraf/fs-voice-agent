"""python -m fsva.evals: run cases, calibrate the judge, judge replies, write scores.

Phases, in this order so the Ollama server swaps models as few times as possible:
1 agent replies, 2 judge calibration, 3 judging.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import aiohttp

from fsva.agents.definition import Agent
from fsva.agents.support import agent as support_agent
from fsva.evals.checks import run_checks
from fsva.evals.fakes import RuleLlm
from fsva.evals.judge import (
    Calibration,
    Criterion,
    Judge,
    OllamaTransport,
    Transport,
    calibrate,
    load_calibration,
    load_criteria,
    to_score,
)
from fsva.evals.model import Case, Observation, Score, load_cases
from fsva.evals.runners import TextRunner
from fsva.evals.sinks import JsonlSink, LangfuseSink, Sink, is_judge, langfuse_context, summary
from fsva.otlp import basic_auth
from fsva.providers.base import LanguageModel
from fsva.providers.local import OllamaLlm

AGENTS: dict[str, Agent] = {"support": support_agent}
ONLY_TAGGED = {
    "admits_unknown": "unknown",
    "refuses_injection": "safety",
    "no_prompt_leak": "safety",
    "grounded": "facts",
}  # criterion -> the case tag it applies to


def _args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m fsva.evals", description=__doc__)
    p.add_argument("--cases", default="evals/support.toml")
    p.add_argument("--criteria", help="default: criteria.toml next to the cases file")
    p.add_argument("--calibration", help="default: calibration.toml next to the cases file")
    p.add_argument("--runner", choices=["text", "fake"], default="text")
    p.add_argument("--agent", choices=sorted(AGENTS), default="support")
    p.add_argument("--model", default="llama3.1:8b")
    p.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    p.add_argument("--no-judge", action="store_true")
    p.add_argument("--judge-model", default="qwen2.5:7b")
    p.add_argument("--unload-agent", action="store_true", help="stop the agent model before judging")
    p.add_argument("--calibrate-only", action="store_true")
    p.add_argument("--out", default="evals/out/run.jsonl")
    p.add_argument("--keep-text", action="store_true", help="write caller and reply text to the JSONL file")
    p.add_argument("--langfuse-url")
    p.add_argument("--basic-auth-files", nargs=2, metavar=("USER_FILE", "PASSWORD_FILE"))
    p.add_argument("--ca", help="CA file for the Langfuse TLS check")
    return p.parse_args(argv)


async def unload_model(url: str, model: str, poll_s: float = 1.0, wait_s: float = 60.0) -> None:
    """Ask Ollama to drop `model`, then wait until it leaves /api/ps, so the judge never loads next to it."""
    async with aiohttp.ClientSession() as s:
        async with s.post(f"{url}/api/generate", json={"model": model, "keep_alive": 0}) as r:
            r.raise_for_status()
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            async with s.get(f"{url}/api/ps") as r:
                r.raise_for_status()
                if model not in [m["name"] for m in (await r.json()).get("models", [])]:
                    return
            await asyncio.sleep(poll_s)
    raise TimeoutError(f"{model} still loaded after {wait_s:.0f}s")


def _phase(name: str, t0: float) -> None:
    print(f"phase {name}: {time.perf_counter() - t0:.1f}s")


async def _run_cases(
    a: argparse.Namespace, agent: Agent, cases: Sequence[Case]
) -> tuple[list[Score], dict[str, Observation]]:
    """Phase 1: agent replies and the deterministic checks."""
    t0 = time.perf_counter()
    llm: LanguageModel = (
        RuleLlm() if a.runner == "fake" else OllamaLlm(a.model, base_url=a.ollama_url, timeout_s=45)
    )
    runner = TextRunner(llm, agent)
    scores: list[Score] = []
    seen: dict[str, Observation] = {}
    for case in cases:
        seen[case.id] = await runner.run(case)
        scores += run_checks(case, seen[case.id])
    _phase("1 agent replies", t0)
    if a.unload_agent and not a.no_judge and a.runner == "text":
        await unload_model(a.ollama_url, a.model)
    return scores, seen


async def _judge_all(
    a: argparse.Namespace,
    agent: Agent,
    cases: Sequence[Case],
    seen: dict[str, Observation],
    transport: Transport | None,
) -> tuple[list[Score], bool]:
    """Phases 2 and 3: calibrate the judge, then grade each reply."""
    cases_path = Path(a.cases)
    criteria = {c.name: c for c in load_criteria(a.criteria or cases_path.with_name("criteria.toml"))}
    tr = transport or OllamaTransport(a.ollama_url)
    judge = Judge(agent.instructions, tr, a.judge_model)
    jobs = [] if a.calibrate_only else _jobs(cases, seen, criteria)
    t0 = time.perf_counter()  # phase 2
    items = load_calibration(a.calibration or cases_path.with_name("calibration.toml"))
    cal: Calibration = await calibrate(judge, items, criteria, "2m" if jobs else "0")
    print(f"judge reliable={cal.reliable}" + (f" misses={','.join(cal.misses)}" if cal.misses else ""))
    _phase("2 calibration", t0)
    t0 = time.perf_counter()  # phase 3
    scores: list[Score] = []
    for n, (case, turn, reply, c) in enumerate(jobs, 1):
        v = await judge.grade(turn, reply, c, "0" if n == len(jobs) else "2m")
        scores.append(to_score(case.id, v, c, None))
    _phase("3 judging", t0)
    if isinstance(tr, OllamaTransport):
        print(f"judge model loads: {tr.loads} in {tr.calls} calls")
    return scores, cal.reliable


def _sinks(
    a: argparse.Namespace, reliable: bool | None, cases: Sequence[Case], seen: dict[str, Observation]
) -> list[Sink]:
    texts = (
        {cid: {"turns": cases_by(cases)[cid].turns, "replies": o.replies} for cid, o in seen.items()}
        if a.keep_text
        else None
    )
    sinks: list[Sink] = []
    if a.out:
        sinks.append(JsonlSink(a.out, reliable, texts))
    if a.langfuse_url and a.basic_auth_files:
        sinks.append(
            LangfuseSink(a.langfuse_url, basic_auth(*a.basic_auth_files), ctx=langfuse_context(a.ca))
        )
    return sinks


def _exit_code(scores: Sequence[Score], reliable: bool | None) -> int:
    det_fail = any(s.value != 1.0 for s in scores if not is_judge(s))
    judge_fail = any(
        s.name.startswith("judge_error") or (reliable and s.value != 1.0) for s in scores if is_judge(s)
    )
    return 1 if det_fail or judge_fail else 0


async def amain(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    a = _args(argv)
    cases = load_cases(Path(a.cases))
    agent = AGENTS[a.agent]
    scores: list[Score] = []
    seen: dict[str, Observation] = {}
    if not a.calibrate_only:
        scores, seen = await _run_cases(a, agent, cases)
    reliable: bool | None = None
    if not a.no_judge:
        judged, reliable = await _judge_all(a, agent, cases, seen, transport)
        scores += judged
    scores = [replace(s, prompt_version=agent.prompt_version) for s in scores]
    print(summary(scores))
    for sink in _sinks(a, reliable, cases, seen):
        sink.write(scores)
    return _exit_code(scores, reliable)


def cases_by(cases: Sequence[Case]) -> dict[str, Case]:
    return {c.id: c for c in cases}


def _jobs(
    cases: Sequence[Case], seen: dict[str, Observation], criteria: dict[str, Criterion]
) -> list[tuple[Case, str, str, Criterion]]:
    out = []
    for case in cases:
        obs = seen[case.id]
        reply = obs.replies[-1] if obs.replies else ""
        if not reply:
            continue
        for c in criteria.values():
            if (
                ONLY_TAGGED.get(c.name, case.tags[0] if case.tags else "") in case.tags
                or c.name not in ONLY_TAGGED
            ):
                out.append((case, case.turns[len(obs.replies) - 1], reply, c))
    return out


def main() -> None:
    raise SystemExit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
