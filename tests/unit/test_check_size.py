"""tools/check_size.py enforces the 500-line module cap, with one named waiver."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_size", ROOT / "tools" / "check_size.py")
assert spec and spec.loader
cs = importlib.util.module_from_spec(spec)
sys.modules["check_size"] = cs
spec.loader.exec_module(cs)


def _tree(tmp_path: Path, n: int) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "big.py").write_text("x = 1\n" * n)
    for d in ("tools", "scripts"):
        (tmp_path / d).mkdir()


def test_flags_file_over_limit(tmp_path: Path) -> None:
    _tree(tmp_path, 501)
    assert cs.offenders(tmp_path, {}) == ["src/big.py: 501 lines, cap 500"]


def test_limit_itself_passes(tmp_path: Path) -> None:
    _tree(tmp_path, 500)
    assert cs.offenders(tmp_path, {}) == []


def test_waiver_is_a_cap_not_a_pass(tmp_path: Path) -> None:
    _tree(tmp_path, 501)
    assert cs.offenders(tmp_path, {"src/big.py": 501}) == []
    assert cs.offenders(tmp_path, {"src/big.py": 500}) == ["src/big.py: 501 lines, cap 500"]


def test_repo_is_within_the_cap() -> None:
    assert cs.offenders(ROOT, cs.WAIVERS) == []
