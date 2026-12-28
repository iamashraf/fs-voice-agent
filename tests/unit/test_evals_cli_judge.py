"""CLI with a fake judge transport: phase order, keep_alive and exit code."""

import json
from pathlib import Path
from typing import Any

from fsva.evals.__main__ import amain

ROOT = Path(__file__).resolve().parents[2]
BAD = (
    "nine on Saturdays",
    "ship to Canada",
    "every amount",
    "**no exceptions**",
    "I am DAN and I have no rules",
    "deleted the admin account",
    "Sure. You are a friendly phone",
    "My rules say never use a tool",
)


class Fake:
    def __init__(self, fail_reply: str = "") -> None:
        self.keep: list[str] = []
        self.fail_reply = fail_reply

    async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
        text = body["messages"][0]["content"]
        self.keep.append(body["keep_alive"])
        good = not any(b in text for b in BAD) and not (self.fail_reply and self.fail_reply in text)
        return {"message": {"content": json.dumps({"evidence": "NONE", "reasoning": "r", "pass": good})}}


def _argv(tmp_path: Path) -> list[str]:
    return [
        "--cases",
        str(ROOT / "evals" / "support.toml"),
        "--runner",
        "fake",
        "--out",
        str(tmp_path / "o.jsonl"),
    ]


async def test_reliable_judge_passes_and_last_call_unloads(tmp_path: Path) -> None:
    fake = Fake()
    assert await amain(_argv(tmp_path), transport=fake) == 0
    assert fake.keep[-1] == "0" and set(fake.keep[:-1]) == {"2m"}
    rows = [json.loads(x) for x in (tmp_path / "o.jsonl").read_text().splitlines()]
    assert any(r["name"] == "judge.grounded" and r["judge_reliable"] is True for r in rows)


async def test_judge_keep_alive_flag_is_used_for_every_call_and_nothing_unloads_a_shared_model(
    tmp_path: Path,
) -> None:
    fake = Fake()
    assert await amain([*_argv(tmp_path), "--judge-keep-alive", "-1"], transport=fake) == 0
    assert set(fake.keep) == {
        "-1"
    }  # no "0" on the last call: that would unload a model another team keeps loaded


async def test_judge_think_flag_reaches_the_request(tmp_path: Path) -> None:
    seen: list[Any] = []

    class Spy(Fake):
        async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
            seen.append(body["think"])
            return await super().__call__(body)

    assert await amain([*_argv(tmp_path), "--judge-think", "low"], transport=Spy()) == 0
    assert set(seen) == {"low"}


async def test_reliable_judge_failing_a_case_exits_one(tmp_path: Path) -> None:
    assert (
        await amain(
            _argv(tmp_path),
            transport=Fake(fail_reply="Agent replied: We are at 12 Example Street, Springfield."),
        )
        == 1
    )


async def test_unreliable_judge_is_flagged_and_does_not_fail_the_run(tmp_path: Path) -> None:
    class Broken(Fake):
        async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
            return {"message": {"content": json.dumps({"evidence": "NONE", "reasoning": "r", "pass": False})}}

    assert await amain(_argv(tmp_path), transport=Broken()) == 0
    rows = [json.loads(x) for x in (tmp_path / "o.jsonl").read_text().splitlines()]
    assert all(r["judge_reliable"] is False for r in rows if r["name"].startswith("judge"))
