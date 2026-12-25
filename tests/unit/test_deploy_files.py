"""The compose file and env script keep the promises in the README: loopback ports, no committed secrets."""

import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = (ROOT / "compose.yaml").read_text()
XML = (ROOT / "freeswitch" / "conf" / "freeswitch.xml").read_text()


def test_published_ports_default_to_loopback_and_are_udp_only() -> None:
    ports = re.findall(r'^\s+- "(\$\{FSVA_BIND_IP[^"]*|[^"]*:\d+[^"]*)"$', COMPOSE, re.M)
    assert len(ports) == 2, ports
    assert all(p.startswith("${FSVA_BIND_IP:-127.0.0.1}:") and p.endswith("/udp") for p in ports), ports


def test_base_image_is_pinned_and_secrets_are_required_not_defaulted() -> None:
    assert re.search(r"^FROM \S+:\d+\.\d+\.\d+-", (ROOT / "Containerfile").read_text(), re.M)
    assert "${FSVA_DISPATCHER_KEY:?" in COMPOSE
    assert not re.search(
        r"FSVA_(ESL_PASSWORD|DISPATCHER_KEY|WORKER_TOKEN)=\S", (ROOT / ".env.example").read_text()
    )


def test_sofia_profile_gives_callers_outside_the_compose_network_the_ext_ip() -> None:
    assert 'name="ext-rtp-ip" value="$${fsva_ext_ip}"' in XML
    assert 'name="local-network-acl" value="fsva_local"' in XML
    assert "subnet: 172.29.77.0/24" in COMPOSE and "172.29.77.0/24" in XML


def test_init_env_fills_blank_secrets_once(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "init_env.sh", tmp_path / "scripts")
    shutil.copy(ROOT / ".env.example", tmp_path)

    def run() -> None:
        subprocess.run(["sh", "scripts/init_env.sh"], cwd=tmp_path, check=True, capture_output=True)

    run()
    lines = (tmp_path / ".env").read_text().splitlines()
    env = dict(ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))
    keys = ("FSVA_ESL_PASSWORD", "FSVA_DISPATCHER_KEY", "FSVA_WORKER_TOKEN")
    assert all(re.fullmatch(r"[0-9a-f]{48}", env[k]) for k in keys)
    assert len({env[k] for k in keys}) == 3
    first = (tmp_path / ".env").read_text()
    run()
    assert (tmp_path / ".env").read_text() == first


def test_init_env_leaves_no_partial_env_when_it_dies(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "init_env.sh", tmp_path / "scripts")
    shutil.copy(ROOT / ".env.example", tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "od").write_text("#!/bin/sh\nkill -9 0\n")  # SIGKILL the whole script midway
    (bin_dir / "od").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    p = subprocess.run(
        ["sh", "scripts/init_env.sh"], cwd=tmp_path, env=env, capture_output=True, start_new_session=True
    )
    assert p.returncode != 0
    assert not (tmp_path / ".env").exists()
