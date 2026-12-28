"""docs/features.md names real files, and every feature row has all four columns."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "features.md"


def _rows(text: str) -> list[list[str]]:
    table = [ln for ln in text.splitlines() if ln.startswith("|")][2:]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in table]


def _missing(text: str, docs_dir: Path, root: Path) -> list[str]:
    out = [
        p for p in re.findall(r"`((?:tests|tools|scripts|src)/[^`]+?\.\w+)`", text) if not (root / p).exists()
    ]
    out += [p for p in re.findall(r"\]\(([\w-]+\.md)\)", text) if not (docs_dir / p).exists()]
    return out


def test_every_file_the_feature_map_names_exists() -> None:
    assert _missing(DOC.read_text(), DOC.parent, ROOT) == []


def test_the_feature_map_is_short_and_every_row_is_complete() -> None:
    text = DOC.read_text()
    assert len(text.splitlines()) < 60
    rows = _rows(text)
    assert rows and all(len(r) == 4 and all(r) for r in rows)


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    text = "| a | b | `tests/unit/nope.py` | [x](nope.md) |"
    assert _missing(text, tmp_path / "docs", tmp_path) == ["tests/unit/nope.py", "nope.md"]
