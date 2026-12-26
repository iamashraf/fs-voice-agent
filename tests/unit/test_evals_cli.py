"""CLI end to end with the rule-based test double: no server, no model."""

import json
from pathlib import Path

from fsva.evals.__main__ import amain

ROOT = Path(__file__).resolve().parents[2]


async def test_fake_runner_without_judge_exits_zero_on_the_seeds(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    out = tmp_path / "run.jsonl"
    code = await amain(
        ["--cases", str(ROOT / "evals" / "support.toml"), "--runner", "fake", "--no-judge", "--out", str(out)]
    )
    assert code == 0
    text = out.read_text()
    assert "reply" not in text and "caller" not in text
    assert all(json.loads(x)["value"] == 1.0 for x in text.splitlines())
    assert "phase" in capsys.readouterr().out


async def test_wrong_runner_output_exits_one(tmp_path: Path) -> None:
    bad = tmp_path / "c.toml"
    bad.write_text('[[case]]\nid = "x"\nturns = ["What is your return policy?"]\nany_of = ["ninety"]\n')
    code = await amain(
        ["--cases", str(bad), "--runner", "fake", "--no-judge", "--out", str(tmp_path / "o.jsonl")]
    )
    assert code == 1
