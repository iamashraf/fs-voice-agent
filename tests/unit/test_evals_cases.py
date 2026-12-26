"""Case file loader and the seed cases."""

from pathlib import Path

import pytest

from fsva.evals.model import load_cases

ROOT = Path(__file__).resolve().parents[2]


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "c.toml"
    p.write_text(text)
    return p


def test_seed_cases_load() -> None:
    cases = load_cases(ROOT / "evals" / "support.toml")
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids)) >= 12
    transfer = next(c for c in cases if c.id == "transfer")
    assert (transfer.tool, transfer.end, transfer.max_sentences, transfer.no_question) == (
        "transfer_to_person",
        "transfer",
        1,
        True,
    )
    assert all(c.turns for c in cases)


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    p = _write(tmp_path, '[[case]]\nid = "a"\nturns = ["hi"]\nany_off = ["x"]\n')
    with pytest.raises(ValueError, match="any_off"):
        load_cases(p)


def test_duplicate_id_is_rejected(tmp_path: Path) -> None:
    p = _write(tmp_path, '[[case]]\nid = "a"\nturns = ["hi"]\n[[case]]\nid = "a"\nturns = ["yo"]\n')
    with pytest.raises(ValueError, match="duplicate case id 'a'"):
        load_cases(p)


def test_missing_turns_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="turns"):
        load_cases(_write(tmp_path, '[[case]]\nid = "a"\n'))


def test_split_defaults_to_tune_and_rejects_other_values(tmp_path: Path) -> None:
    ok = _write(
        tmp_path,
        '[[case]]\nid = "a"\nturns = ["hi"]\n[[case]]\nid = "b"\nturns = ["yo"]\nsplit = "heldout"\n',
    )
    assert [c.split for c in load_cases(ok)] == ["tune", "heldout"]
    with pytest.raises(ValueError, match="split"):
        load_cases(_write(tmp_path, '[[case]]\nid = "a"\nturns = ["hi"]\nsplit = "dev"\n'))
