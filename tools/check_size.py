"""Fail when a Python file under src, tools or scripts is longer than 500 lines. Stdlib only."""

import sys
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRS = ("src", "tools", "scripts")
LIMIT = 500
# Single-actor state machine: splitting it would spread shared state. The cap is its current size and must not grow.
WAIVERS: dict[str, int] = {"src/fsva/session/session.py": 710}


def offenders(root: Path, waivers: Mapping[str, int], limit: int = LIMIT) -> list[str]:
    bad = []
    for d in DIRS:
        for path in sorted((root / d).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            n = len(path.read_text().splitlines())
            cap = waivers.get(rel, limit)
            if n > cap:
                bad.append(f"{rel}: {n} lines, cap {cap}")
    return bad


def main() -> int:
    bad = offenders(ROOT, WAIVERS)
    print("\n".join(bad) if bad else "size ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
