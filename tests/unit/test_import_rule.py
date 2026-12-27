"""Import rule (spec section 2) and framework rule (spec section 1)."""

import ast
import importlib.util
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "fsva"
FORBIDDEN = ("fsva.transport.earshot", "fsva.dispatcher", "fsva.worker")
# agents and replies must not know how a call is carried or placed, so they stay transport-neutral
FORBIDDEN_NEUTRAL = (*FORBIDDEN, "fsva.transport", "fsva.placement")
VOICE_FRAMEWORKS = ("pipecat", "livekit", "vocode", "bolna", "vapi", "retell")
LANGGRAPH_ALLOWED = {"replies/langgraph_engine.py", "agents/login_help.py"}


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def _violations(pkgs: tuple[str, ...], forbidden: tuple[str, ...]) -> list[str]:
    bad: list[str] = []
    for pkg in pkgs:
        for path in (SRC / pkg).rglob("*.py"):
            for name in _imports(path):
                low = name.lower()
                if (
                    name.startswith(forbidden)
                    or "freeswitch" in low
                    or "earshot" in low
                    or "esl" == name.split(".")[0]
                ):
                    bad.append(f"{path.relative_to(SRC)}: {name}")
    return bad


def test_core_packages_do_not_import_transport_dispatcher_worker_or_freeswitch() -> None:
    assert _violations(("session", "turn", "providers"), FORBIDDEN) == []


def test_agents_and_replies_do_not_import_transport_placement_or_freeswitch() -> None:
    assert _violations(("agents", "replies"), FORBIDDEN_NEUTRAL) == []


def test_no_voice_framework_installed() -> None:
    assert [m for m in VOICE_FRAMEWORKS if importlib.util.find_spec(m) is not None] == []


def test_langgraph_and_langchain_only_in_their_module() -> None:
    bad = []
    for path in SRC.rglob("*.py"):
        rel = str(path.relative_to(SRC))
        for name in _imports(path):
            root = name.split(".")[0]
            if root.startswith("langchain") or (root == "langgraph" and rel not in LANGGRAPH_ALLOWED):
                bad.append(f"{rel}: {name}")
    assert bad == []
