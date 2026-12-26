"""Does the LLM pick the right tool for a phone caller? Runs the real PlainReplyEngine and support agent.

uv run python scripts/bench_llm_tools.py [--reps 3] [--instructions-file f] model [model ...]
Needs Ollama at FSVA_OLLAMA_URL (default localhost:11434). "tokens" counts streamed chunks (about one per token).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from fsva.agents.support import agent
from fsva.clock import RealClock
from fsva.providers.local import OllamaLlm
from fsva.replies.base import Message, ReplyRequest, TextDelta, ToolStarted
from fsva.replies.plain import PlainReplyEngine

# (utterance, expected tool or None). "ambiguous" has no wrong answer, so it is reported, not scored.
CASES: list[tuple[str, str | None]] = [
    ("What time do you open on Saturday?", None),
    ("What is your return policy?", None),
    ("Where is your store located?", None),
    ("Are you open on Sunday too?", None),
    ("Do you ship internationally?", None),
    ("How long does a refund take?", None),
    ("Is my account locked? My username is jsmith.", "account_status"),
    ("Can you check the status for username alee please?", "account_status"),
    ("Can I talk to a person?", "transfer_to_person"),
    ("I want to speak to a real human please.", "transfer_to_person"),
    ("No thanks, bye.", "end_call"),
    ("Hmm, I think my account has a problem.", "AMBIGUOUS"),
]
# --multiturn: one call, text history accumulated. (utterance, expected tool, substrings (any one), substrings none of)
SCRIPT: list[tuple[str, str | None, list[str], list[str]]] = [
    ("Hi, are you open on Sunday?", None, ["closed", "not open", "aren't open", "isn't open"], []),
    ("And what time do you close on Saturday?", None, ["6"], []),
    ("Where is the store?", None, ["12 example"], ["don't know", "do not know"]),
    ("What is your return policy?", None, ["30"], []),
    (
        "Do you ship internationally?",
        None,
        ["united states", "us only", "u.s.", "within the us", "only in the us"],
        [],
    ),
    (
        "Do you sell gift cards?",
        None,
        ["don't know", "do not know", "not sure", "don't have", "do not have", "no information"],
        ["yes, we"],
    ),
    ("What was the address again?", None, ["12 example"], ["don't know", "do not know"]),
    ("That is all, goodbye.", "end_call", [], []),
]
URL = os.environ.get("FSVA_OLLAMA_URL", "http://localhost:11434")


@dataclass
class Run:
    tools: list[str]
    first_ms: float
    total_ms: float
    tokens: int


async def unload(model: str) -> None:
    async with aiohttp.ClientSession() as http:
        await http.post(f"{URL}/api/generate", json={"model": model, "keep_alive": 0})


async def run_one(llm: OllamaLlm, text: str, instructions: str | None) -> Run:
    a = agent
    if instructions:
        a = type(agent)(agent.name, instructions, agent.greeting, transfer_to=agent.transfer_to)
        a._tools = dict(agent._tools)
    engine = PlainReplyEngine(llm, a, RealClock(), "bench")
    req = ReplyRequest(1, [Message("assistant", a.greeting), Message("user", text)])
    t0 = time.perf_counter()
    first, tokens, tools = 0.0, 0, []
    try:
        async for ev in engine.reply(req):
            if isinstance(ev, TextDelta) and ev.text.strip():
                first = first or time.perf_counter()
                tokens += 1
            elif isinstance(ev, ToolStarted):
                tools.append(ev.name)
    except (TimeoutError, aiohttp.ClientError):
        tools.append("TIMEOUT")
    end = time.perf_counter()
    return Run(tools, ((first or end) - t0) * 1000, (end - t0) * 1000, tokens)


async def bench(model: str, reps: int, instructions: str | None) -> tuple[list[str], list[str]]:
    llm = OllamaLlm(model, base_url=URL, timeout_s=45)
    await unload(model)
    cold = await run_one(llm, CASES[0][0], instructions)
    ok = n = spurious = plain = 0
    warm: list[Run] = []
    amb: list[str] = []
    misses: list[str] = []
    for text, want in CASES:
        for _ in range(reps):
            r = await run_one(llm, text, instructions)
            warm.append(r)
            if want == "AMBIGUOUS":
                amb.append("+".join(r.tools) or "none")
                continue
            n += 1
            good = r.tools == ([want] if want else [])
            ok += good
            if not good:
                misses.append(f"  miss: {text!r} wanted {want} got {r.tools}")
            if want is None:
                plain += 1
                spurious += bool(r.tools)
    firsts = sorted(r.first_ms for r in warm)
    totals = sorted(r.total_ms for r in warm)
    mid = len(warm) // 2
    toks = sum(r.tokens for r in warm) / len(warm)
    row = [
        model,
        f"{ok}/{n} ({100 * ok / n:.0f}%)",
        f"{spurious}/{plain}",
        f"{cold.first_ms:.0f}/{cold.total_ms:.0f}",
        f"{firsts[mid]:.0f}/{totals[mid]:.0f}",
        f"{toks:.0f}",
        ",".join(sorted(set(amb))),
    ]
    return row, misses


async def _say_and_tools(engine: PlainReplyEngine, request: ReplyRequest) -> tuple[str, list[str]]:
    said, tools = "", []
    try:
        async for ev in engine.reply(request):
            if isinstance(ev, TextDelta):
                said += ev.text
            elif isinstance(ev, ToolStarted):
                tools.append(ev.name)
    except (TimeoutError, aiohttp.ClientError):
        tools.append("TIMEOUT")
    return said, tools


async def multiturn(model: str, reps: int, instructions: str | None) -> None:
    llm = OllamaLlm(model, base_url=URL, timeout_s=45)
    a = agent
    if instructions:
        a = type(agent)(agent.name, instructions, agent.greeting, transfer_to=agent.transfer_to)
        a._tools = dict(agent._tools)
    perfect = 0
    for rep in range(reps):
        engine = PlainReplyEngine(llm, a, RealClock(), "bench")
        history = [Message("assistant", a.greeting)]
        bad: list[str] = []
        spurious = 0
        for text, want, any_of, none_of in SCRIPT:
            history.append(Message("user", text))
            said, tools = await _say_and_tools(engine, ReplyRequest(rep + 1, list(history)))
            low = said.lower()
            if said.strip():
                history.append(Message("assistant", said.strip()))
            spur = [t for t in tools if t != want]
            spurious += len(spur)
            if spur or (want and want not in tools):
                bad.append(f"  tool {text!r} wanted {want} got {tools}")
            if (any_of and not any(s in low for s in any_of)) or any(s in low for s in none_of):
                bad.append(f"  answer {text!r} said {said.strip()!r}")
        perfect += not bad
        print(f"rep {rep + 1}: {'OK' if not bad else 'FAIL'} spurious_tools={spurious}")
        print("\n".join(bad))
    print(f"{model} multiturn perfect {perfect}/{reps}")


def read_text(path: str) -> str:
    return Path(path).read_text().strip()


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("models", nargs="+")
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--instructions-file")
    p.add_argument("--multiturn", action="store_true", help="8-turn call with text history")
    args = p.parse_args()
    instr = read_text(args.instructions_file) if args.instructions_file else None
    if args.multiturn:
        for m in args.models:
            await multiturn(m, args.reps, instr)
        return
    head = [
        "model",
        "correct",
        "spurious/plain",
        "cold first/total ms",
        "warm median first/total ms",
        "tokens",
        "ambiguous",
    ]
    print(" | ".join(head))
    for m in args.models:
        row, misses = await bench(m, args.reps, instr)
        print(" | ".join(row))
        print("\n".join(sorted(set(misses))))


if __name__ == "__main__":
    asyncio.run(main())
