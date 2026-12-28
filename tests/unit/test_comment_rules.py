"""The repo's ruff config rejects commented-out code."""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _ruff(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    f = tmp_path / "sample.py"
    f.write_text(body)
    exe = shutil.which("ruff", path=str(Path(sys.executable).parent))
    assert exe, "ruff is a dev dependency"
    return subprocess.run(
        [exe, "check", "--config", str(ROOT / "pyproject.toml"), "--no-cache", str(f)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_commented_out_code_is_rejected(tmp_path: Path) -> None:
    out = _ruff(tmp_path, "x = 1\n# y = compute(x)\n")
    assert out.returncode == 1 and "ERA001" in out.stdout


def test_a_comment_that_says_why_is_accepted(tmp_path: Path) -> None:
    out = _ruff(tmp_path, "x = 1  # the module counts from 1, not 0\n")
    assert out.returncode == 0, out.stdout
