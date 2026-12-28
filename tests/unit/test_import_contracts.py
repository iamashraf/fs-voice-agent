"""Import contracts: which package may import which.

Each package lists the packages it must not import. A lower package never reaches up to a higher one, so a
change in the transport cannot break the session, and the session can be tested without a call.
"""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "fsva"
ALL = {
    "agents", "dispatcher", "evals", "metrics", "placement", "providers", "replies", "session",
    "transport", "turn", "worker",
}  # fmt: skip

# importer -> packages it must not import
FORBIDDEN: dict[str, set[str]] = {
    "turn": ALL - {"turn", "metrics"},
    "providers": {"replies", "session", "turn", "transport", "dispatcher", "placement", "worker", "evals"},
    "transport": ALL - {"transport", "metrics"},
    "dispatcher": ALL - {"dispatcher", "placement", "metrics"},
    "placement": ALL - {"placement", "dispatcher", "metrics"},
    "agents": {"session", "turn", "transport", "dispatcher", "placement", "worker", "evals"},
    "replies": {"session", "turn", "transport", "dispatcher", "placement", "worker", "evals"},
    "session": {"dispatcher", "placement", "worker", "evals"},
    "evals": {"session", "turn", "transport", "dispatcher", "placement", "worker"},
    "metrics": ALL - {"metrics"},
}
FIX = (
    "Fix: move the shared type or function down into the lower package (or into fsva.audio, fsva.clock, "
    "fsva.reasons), or pass it in as an argument or a Protocol. Do not import upward."
)
# Two-way imports that exist today. A new cycle fails the test. When one is removed, delete it here.
KNOWN_CYCLES = {
    frozenset({"agents", "replies"}),
    frozenset({"agents", "providers"}),
    frozenset({"dispatcher", "placement"}),
    frozenset({"inbox", "transport"}),
}


def _package(path: Path, src: Path) -> str:
    first = path.relative_to(src).parts[0]
    return first.removesuffix(".py")


def _targets(tree: ast.AST) -> set[str]:
    """Top-level fsva packages a module imports, at any depth in the file (lazy imports count)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[1] for a in node.names if a.name.startswith("fsva."))
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("fsva."):
                found.add(node.module.split(".")[1])
            elif node.module == "fsva":
                found.update(a.name for a in node.names)
    return found


def edges(src: Path) -> set[tuple[str, str, str]]:
    """(importer package, imported package, file) for every cross-package import under src."""
    out: set[tuple[str, str, str]] = set()
    for path in src.rglob("*.py"):
        pkg = _package(path, src)
        for target in _targets(ast.parse(path.read_text())):
            if target != pkg:
                out.add((pkg, target, str(path.relative_to(src))))
    return out


def violations(src: Path) -> list[str]:
    return sorted(
        f"fsva.{pkg} must not import fsva.{target} ({file}). {FIX}"
        for pkg, target, file in edges(src)
        if target in FORBIDDEN.get(pkg, set())
    )


def cycles(src: Path) -> set[frozenset[str]]:
    pairs = {(a, b) for a, b, _ in edges(src)}
    return {frozenset(p) for p in pairs if p[::-1] in pairs}


def test_no_package_imports_a_package_above_it() -> None:
    assert violations(SRC) == []


def test_the_only_two_way_imports_are_the_known_ones() -> None:
    assert cycles(SRC) == KNOWN_CYCLES


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body)
    return tmp_path


@pytest.mark.parametrize(
    "body",
    [
        "from fsva.session import Session\n",
        "import fsva.session\n",
        "from fsva import session\n",
        "def late():\n    from fsva.session.session import Session\n",
    ],
)
def test_an_upward_import_is_reported_with_what_to_do_instead(tmp_path: Path, body: str) -> None:
    src = _tree(tmp_path, {"turn/vad.py": body, "session/session.py": "X = 1\n"})
    [msg] = violations(src)
    assert msg.startswith("fsva.turn must not import fsva.session (turn/vad.py).")
    assert "Fix: move the shared type or function down" in msg


def test_an_allowed_import_and_an_import_inside_the_same_package_are_not_reported(tmp_path: Path) -> None:
    src = _tree(
        tmp_path,
        {
            "session/session.py": "from fsva.turn import Vad\nfrom fsva.session import state\n",
            "turn/vad.py": "X = 1\n",
        },
    )
    assert violations(src) == []


def test_a_new_two_way_import_is_found(tmp_path: Path) -> None:
    src = _tree(
        tmp_path,
        {"turn/a.py": "from fsva.providers import x\n", "providers/b.py": "from fsva.turn import y\n"},
    )
    assert cycles(src) == {frozenset({"turn", "providers"})}
