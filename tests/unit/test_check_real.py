"""scripts/check_real.sh names what the "real" profile still needs and the command that fixes it."""

import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_real.sh"
MODELS = ("silero_vad.onnx", "kokoro-v1.0.onnx", "voices-v1.0.bin")


def _run(
    tmp: Path,
    *,
    tags: str | None,
    files: tuple[str, ...] = MODELS,
    tools: tuple[str, ...] = ("podman", "uv", "ollama"),
    model: str | None = None,
) -> subprocess.CompletedProcess[str]:
    (tmp / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp / "scripts" / "check_real.sh")
    (tmp / "models").mkdir()
    for name in files:
        (tmp / "models" / name).write_bytes(b"x")
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    for tool in (*tools, "curl"):
        stub = bin_dir / tool
        if tool == "curl":  # the Ollama server: answers with its model list, or is down
            stub.write_text(f"#!/bin/sh\n{'echo ' + repr(tags) if tags is not None else 'exit 7'}\n")
        else:
            stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp)}
    if model:
        env["FSVA_OLLAMA_MODEL"] = model
    return subprocess.run(
        ["/bin/sh", str(tmp / "scripts" / "check_real.sh")], capture_output=True, text=True, env=env, cwd=tmp
    )


def test_everything_present_passes(tmp_path: Path) -> None:
    r = _run(tmp_path, tags='{"models":[{"name":"llama3.1:8b"}]}')
    assert r.returncode == 0, r.stdout
    assert "MISS" not in r.stdout


def test_untagged_model_name_matches_its_latest_tag(tmp_path: Path) -> None:
    r = _run(tmp_path, tags='{"models":[{"name":"llama3.2:latest"}]}', model="llama3.2")
    assert r.returncode == 0, r.stdout


def test_ollama_down_says_how_to_start_it(tmp_path: Path) -> None:
    r = _run(tmp_path, tags=None)
    assert r.returncode == 1
    assert "ollama serve" in r.stdout


def test_missing_model_says_the_pull_command(tmp_path: Path) -> None:
    r = _run(tmp_path, tags='{"models":[{"name":"qwen3:4b"}]}')
    assert r.returncode == 1
    assert "ollama pull llama3.1:8b" in r.stdout


def test_missing_kokoro_files_say_the_fetch_command(tmp_path: Path) -> None:
    r = _run(tmp_path, tags='{"models":[{"name":"llama3.1:8b"}]}', files=("silero_vad.onnx",))
    assert r.returncode == 1
    assert "scripts/fetch_models.sh kokoro" in r.stdout


def test_missing_tool_is_named(tmp_path: Path) -> None:
    r = _run(tmp_path, tags='{"models":[{"name":"llama3.1:8b"}]}', tools=("podman", "uv"))
    assert r.returncode == 1
    assert "ollama" in r.stdout and "MISS" in r.stdout
