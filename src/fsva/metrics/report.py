"""Latency report from the worker's JSON log (spec section 10).

Main number: speech_end -> audio_heard (the echo of the mark after the first 20 ms).
Lines with event=earshot_turn (response_ms from the module's earshot::turn event, collected
in live tests) are summarised next to it.

    fsva-latency-report logs/worker.jsonl [logs/earshot_turns.jsonl]
"""

from __future__ import annotations

import json
import statistics
import sys
from collections.abc import Iterable
from typing import Any

STAGES = (
    "stt_final_ms",
    "turn_committed_ms",
    "llm_first_token_ms",
    "tts_first_audio_ms",
    "audio_sent_ms",
    "audio_heard_ms",
)


def report(lines: Iterable[str]) -> dict[str, Any]:
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    turns = [
        r for r in rows if r.get("event") == "turn" and not r.get("fixed") and r.get("outcome") == "completed"
    ]
    medians = {s: statistics.median(v) for s in STAGES if (v := [r[s] for r in turns if s in r])}
    module = [r["response_ms"] for r in rows if r.get("event") == "earshot_turn" and "response_ms" in r]
    return {
        "turns": len(turns),
        "median_ms": medians,
        "module_response_ms_median": statistics.median(module) if module else None,
    }


def main() -> None:
    lines: list[str] = []
    for path in sys.argv[1:]:
        with open(path) as f:
            lines += f.readlines()
    out = report(lines)
    print(f"completed turns: {out['turns']}  (all times from speech_end, ms)")
    for stage, ms in out["median_ms"].items():
        print(f"  {stage:<22} {ms:>7.0f}")
    if out["module_response_ms_median"] is not None:
        print(
            f"  {'earshot response_ms':<22} {out['module_response_ms_median']:>7.0f}  (module's own measure)"
        )


if __name__ == "__main__":
    main()
