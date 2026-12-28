"""The compose file and env script keep the promises in the README: loopback ports, no committed secrets."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = (ROOT / "compose.yaml").read_text()
XML = (ROOT / "freeswitch" / "conf" / "freeswitch.xml").read_text()


def test_esl_port_reaches_dispatcher_and_freeswitch_but_is_not_published() -> None:
    assert "FSVA_ESL_PORT: ${FSVA_ESL_PORT:-8022}" in COMPOSE
    assert "FSVA_ESL_PEER: dispatcher:${FSVA_ESL_PORT:-8022}" in COMPOSE
    assert "8022" not in "".join(re.findall(r'^\s+- "[^"]*:\d+[^"]*"$', COMPOSE, re.M))


def test_published_ports_default_to_loopback_and_are_only_sip_rtp_and_websocket() -> None:
    ports = re.findall(r'^\s+- "(\$\{FSVA_BIND_IP[^"]*|[^"]*:\d+[^"]*)"$', COMPOSE, re.M)
    assert ports == [
        "${FSVA_BIND_IP:-127.0.0.1}:5080:5080/udp",
        "${FSVA_WS_BIND_IP:-127.0.0.1}:5066:5066/tcp",  # its own variable: see the next test
        "${FSVA_BIND_IP:-127.0.0.1}:16384-16484:16384-16484/udp",
        "${FSVA_BIND_IP:-127.0.0.1}:5060:5060/udp",  # kamailio profile only
    ], ports
    assert 'name="ws-binding" value=":5066"' in XML


def test_the_browser_websocket_port_has_its_own_bind_variable_that_does_not_follow_the_lan_one() -> None:
    # 5066 has no login and no Origin check: opening SIP to a LAN phone (FSVA_BIND_IP) must not open it.
    (line,) = [ln for ln in COMPOSE.splitlines() if ":5066:5066/tcp" in ln]
    assert "FSVA_WS_BIND_IP:-127.0.0.1" in line and "FSVA_BIND_IP" not in line
    env_example = (ROOT / ".env.example").read_text()
    assert re.search(r"^FSVA_WS_BIND_IP=127\.0\.0\.1$", env_example, re.M)
    lan = (ROOT / "docs" / "real-call.md").read_text().split("## Beyond localhost", 1)[1].split("\n## ", 1)[0]
    assert "FSVA_WS_BIND_IP" in lan and "loopback" in lan  # the LAN recipe says to leave 5066 alone


def test_kamailio_front_is_opt_in_hardened_and_loopback_only() -> None:
    block = COMPOSE.split("\n  kamailio:\n", 1)[1].split("\n\n", 1)[0]
    assert 'profiles: ["kamailio"]' in block
    assert "<<: *hardening" in block  # read_only, cap_drop ALL, no-new-privileges, init, pids limit
    assert "mem_limit:" in block and "/run/kamailio" in block
    assert re.findall(r'- "(.*:\d+/udp)"', block) == ["${FSVA_BIND_IP:-127.0.0.1}:5060:5060/udp"]
    assert "172.29.77.250" in block and "172.29.77.250/32" in XML  # fsva_local treats it as outside


def test_every_hop_logs_the_sip_call_id_so_a_call_can_be_traced() -> None:
    assert "$(ci{" in (ROOT / "kamailio" / "kamailio.cfg").read_text()
    for name in ("fsva_place.lua", "fsva_direct.lua"):
        assert "sip_call_id" in (ROOT / "freeswitch" / "scripts" / name).read_text(), name


LUA_SAFE_ID = 'local function safe_id(v) return (tostring(v or ""):sub(1, 128):gsub("[^%w%.%-_@:]", "?")) end'
HOSTILE = "abc123@10.0.0.1\r\n INFO fake-line uuid=evil \x1b[31m%s${jndi:x}" + "z" * 300


def _lua_class_to_python(lua_class: str) -> str:
    return lua_class.replace("%w", "A-Za-z0-9").replace("%.", "\\.").replace("%-", "\\-")


@pytest.mark.parametrize("name", ["fsva_place.lua", "fsva_direct.lua"])
def test_lua_scripts_charset_check_and_cap_the_call_id_before_logging_it(name: str) -> None:
    src = (ROOT / "freeswitch" / "scripts" / name).read_text()
    assert LUA_SAFE_ID in src, name
    assert 'sip_call_id=" .. safe_id(session:getVariable("sip_call_id"))' in src, name
    assert 'sip_call_id=" .. (session' not in src, name  # no raw value reaches the log
    cls = re.search(r'gsub\("(\[\^[^"]+\])"', src)
    assert cls is not None
    out = re.sub(_lua_class_to_python(cls.group(1)), "?", HOSTILE[:128])
    assert re.fullmatch(r"[A-Za-z0-9.@_:?-]{1,128}", out) and "\n" not in out and "\x1b" not in out


def test_kamailio_charset_checks_and_caps_the_call_id_before_logging_it() -> None:
    cfg = (ROOT / "kamailio" / "kamailio.cfg").read_text()
    assert "callid=$ci" not in cfg  # the raw value
    m = re.search(r"callid=\$\(ci\{s\.substr,0,128\}\{re\.subst,/(\[\^[^/]+\])/\?/gs\}\)", cfg)
    assert m is not None
    out = re.sub(m.group(1), "?", HOSTILE[:128])
    assert re.fullmatch(r"[A-Za-z0-9.@_:?-]{1,128}", out) and "\n" not in out and "\x1b" not in out


def _switch_param(name: str) -> int:
    m = re.search(rf'<param name="{name}" value="(\d+)"/>', XML)
    assert m is not None, f"freeswitch.xml has no {name}"
    return int(m.group(1))


def test_freeswitch_session_limits_are_set_and_sit_between_worker_capacity_and_the_rtp_slot_count() -> None:
    capacity = int(re.search(r"FSVA_CAPACITY:-(\d+)", COMPOSE).group(1))  # type: ignore[union-attr]
    slots = (
        _switch_param("rtp-end-port") - _switch_param("rtp-start-port")
    ) // 2  # the allocator hands out even ports only
    limit = _switch_param("max-sessions")
    assert (
        capacity <= limit <= slots
    )  # one session with audio takes one slot, so the cap trips before the ports run out
    assert capacity <= _switch_param("sessions-per-second") <= limit


def test_kamailio_cfg_parses_in_the_image() -> None:
    engine = shutil.which("podman") or shutil.which("docker")
    image = "fsva-kamailio:0.1.0"
    if not engine or subprocess.run([engine, "image", "exists", image], capture_output=True).returncode:
        pytest.skip(f"{image} not built (podman build -t {image} -f kamailio/Containerfile kamailio)")
    p = subprocess.run(  # the working-tree cfg goes in on stdin: no bind mount, so it also works on podman machine
        [engine, "run", "--rm", "-i", image, "sh", "-c", "cat >/tmp/c.cfg && kamailio -c -f /tmp/c.cfg"],
        input=(ROOT / "kamailio" / "kamailio.cfg").read_text(),
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0 and "config file ok" in p.stdout + p.stderr, p.stdout + p.stderr


def test_base_image_is_pinned_and_secrets_are_required_not_defaulted() -> None:
    assert re.search(r"^FROM \S+:\d+\.\d+\.\d+-", (ROOT / "Containerfile").read_text(), re.M)
    assert "${FSVA_DISPATCHER_KEY:?" in COMPOSE
    assert not re.search(
        r"FSVA_(ESL_PASSWORD|ESL_KEY|DISPATCHER_KEY|WORKER_TOKEN)=\S", (ROOT / ".env.example").read_text()
    )


def test_vendored_base_pins_freeswitch_1_11_5_and_applies_no_patch_by_default() -> None:
    base = (ROOT / "freeswitch" / "base" / "Containerfile").read_text()
    assert "ARG FS_COMMIT=4bd5e8085484b876ef69813d75bc73bbebf660cb" in base
    assert re.search(r"^ARG DEBIAN=\S+@sha256:[0-9a-f]{64}$", base, re.M)
    assert "RUN --mount=type=tmpfs,target=/usr/src build-fs\n" in base  # fs-base: no patch argument
    assert base.count("git apply") == 1  # inside build-fs, and only when it gets a patch file
    assert base.index("build-fs /opt/3248.patch") > base.index("AS fs-base-3248")  # optional target only
    fsva = (ROOT / "freeswitch" / "Containerfile").read_text()
    assert "ARG FS_BASE=localhost/fs-base:1.11.5-3248" in fsva
    assert "git apply" not in fsva and "COPY patches" not in fsva
    assert "d1f274832abc77b699171c2b237c9fdb786e8682" in fsva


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
    keys = ("FSVA_ESL_PASSWORD", "FSVA_ESL_KEY", "FSVA_DISPATCHER_KEY", "FSVA_WORKER_TOKEN")
    assert all(re.fullmatch(r"[0-9a-f]{48}", env[k]) for k in keys)
    assert len({env[k] for k in keys}) == len(keys)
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


def _service(name: str) -> str:
    return COMPOSE.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]


def test_no_service_gets_secrets_through_env_file() -> None:
    assert "env_file" not in re.sub(r"#.*", "", COMPOSE)
    fs = _service("freeswitch")
    assert "FSVA_WORKER_TOKEN: ${FSVA_WORKER_TOKEN" in fs  # direct mode needs it, nobody else does
    for name in ("dispatcher", "worker", "worker-real", "models-init", "kamailio", "caller"):
        assert "FSVA_WORKER_TOKEN" not in _service(name), name


def test_freeswitch_lists_only_the_env_vars_it_reads() -> None:
    env = set(re.findall(r"^      (FSVA_\w+):", _service("freeswitch"), re.M))
    assert env == {
        "FSVA_DISPATCHER_URL",
        "FSVA_DISPATCHER_KEY",
        "FSVA_ESL_KEY",
        "FSVA_ESL_PASSWORD",
        "FSVA_ESL_PEER",
        "FSVA_EXT_IP",
        "FSVA_WORKER_TOKEN",
        "FSVA_WORKER_URL",
    }
    assert set(re.findall(r"\$\{(FSVA_\w+)", XML)) <= env | {"FSVA_BIND_IP"}


def test_hardening_anchor_is_merged_and_worker_real_restarts_a_bounded_number_of_times() -> None:
    for name in ("freeswitch", "dispatcher", "worker", "worker-real", "kamailio"):
        assert "<<: *hardening" in _service(name), name
    assert "restart: on-failure:5" in _service("worker-real")
    assert COMPOSE.count("&http-health") == 1 and COMPOSE.count("*http-health") == 1


def test_esl_key_goes_to_the_dispatcher_and_freeswitch_only_and_is_not_the_fs_cli_password() -> None:
    for name in ("dispatcher", "freeswitch"):
        assert "FSVA_ESL_KEY: ${FSVA_ESL_KEY" in _service(name), name
    for name in ("worker", "worker-real", "kamailio", "caller"):
        assert "FSVA_ESL_KEY" not in _service(name), name
    assert "FSVA_ESL_KEY" in (ROOT / ".env.example").read_text()


def test_worker_capacity_can_be_set_from_the_environment_so_verify_live_can_make_it_busy() -> None:
    assert "FSVA_CAPACITY: ${FSVA_CAPACITY:-8}" in _service("worker")


def _init_env(tmp_path: Path, env_text: str | None = None) -> subprocess.CompletedProcess[bytes]:
    (tmp_path / "scripts").mkdir(exist_ok=True)
    shutil.copy(ROOT / "scripts" / "init_env.sh", tmp_path / "scripts")
    shutil.copy(ROOT / ".env.example", tmp_path)
    if env_text is not None:
        (tmp_path / ".env").write_text(env_text)
    return subprocess.run(["sh", "scripts/init_env.sh"], cwd=tmp_path, capture_output=True)


def _env(tmp_path: Path) -> dict[str, str]:
    lines = (tmp_path / ".env").read_text().splitlines()
    return dict(ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))


def test_init_env_gives_each_worker_service_its_own_key_and_writes_only_hashes_to_the_roster(
    tmp_path: Path,
) -> None:
    assert _init_env(tmp_path).returncode == 0
    env = _env(tmp_path)
    keys = {"worker": env["FSVA_WORKER_KEY_FAKE"], "worker-real": env["FSVA_WORKER_KEY_REAL"]}
    assert all(re.fullmatch(r"[0-9a-f]{48}", k) for k in keys.values())
    assert len({*keys.values(), env["FSVA_DISPATCHER_KEY"]}) == 3
    text = (tmp_path / "roster.json").read_text()
    roster = json.loads(text)["workers"]
    assert {w["worker_id"] for w in roster} == set(keys)  # every worker service, whatever the profile
    for w in roster:
        assert w["key_sha256"] == hashlib.sha256(keys[w["worker_id"]].encode()).hexdigest()
        assert w["address"] == "ws://worker:8765/earshot"
    assert not any(k in text for k in [*keys.values(), env["FSVA_DISPATCHER_KEY"]])


def test_init_env_adds_worker_keys_to_an_older_env_and_touches_nothing_else(tmp_path: Path) -> None:
    old = (
        "FSVA_ESL_PASSWORD=aaa\nFSVA_ESL_KEY=bbb\nFSVA_DISPATCHER_KEY="
        + "c" * 48
        + "\nFSVA_BIND_IP=10.1.2.3\n"
    )
    assert _init_env(tmp_path, old).returncode == 0
    new = (tmp_path / ".env").read_text()
    assert new.startswith(old)  # nothing existing is rewritten
    env = _env(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{48}", env["FSVA_WORKER_KEY_FAKE"])
    assert re.fullmatch(r"[0-9a-f]{48}", env["FSVA_WORKER_KEY_REAL"])
    assert (tmp_path / "roster.json").is_file()
    again = _init_env(tmp_path)
    assert again.returncode == 0 and (tmp_path / ".env").read_text() == new


def test_init_env_refuses_a_worker_key_under_32_characters_and_writes_no_roster(tmp_path: Path) -> None:
    p = _init_env(tmp_path, "FSVA_WORKER_KEY_FAKE=short\nFSVA_WORKER_KEY_REAL=" + "d" * 48 + "\n")
    assert p.returncode != 0 and b"32" in p.stderr + p.stdout
    assert not (tmp_path / "roster.json").exists()


def test_compose_gives_workers_their_own_key_and_id_and_the_dispatcher_only_the_roster() -> None:
    disp, fake, real = _service("dispatcher"), _service("worker"), _service("worker-real")
    assert "FSVA_WORKER_ROSTER: /run/fsva/roster.json" in disp
    assert "./roster.json:/run/fsva/roster.json:ro" in disp
    assert "FSVA_WORKER_KEY" not in disp  # it holds hashes, never a worker key
    assert "FSVA_WORKER_KEY: ${FSVA_WORKER_KEY_FAKE:?" in fake and "FSVA_WORKER_ID: worker\n" in fake
    assert "FSVA_WORKER_KEY: ${FSVA_WORKER_KEY_REAL:?" in real and "FSVA_WORKER_ID: worker-real\n" in real
    for svc in (fake, real):
        assert "FSVA_DISPATCHER_KEY" not in svc  # the FreeSWITCH key is not a worker credential
    for name in ("freeswitch", "kamailio", "caller", "models-init"):
        assert "FSVA_WORKER_KEY" not in _service(name), name
    assert "roster.json" in (ROOT / ".gitignore").read_text().split()
    env_example = (ROOT / ".env.example").read_text()
    assert re.search(r"^FSVA_WORKER_KEY_FAKE=$", env_example, re.M)
    assert re.search(r"^FSVA_WORKER_KEY_REAL=$", env_example, re.M)


def test_init_env_refuses_a_worker_key_that_equals_another_key_and_names_both(tmp_path: Path) -> None:
    other = "e" * 48
    for a, b in (
        ("FSVA_WORKER_KEY_FAKE", "FSVA_DISPATCHER_KEY"),
        ("FSVA_WORKER_KEY_FAKE", "FSVA_WORKER_KEY_REAL"),
    ):
        shutil.rmtree(tmp_path, ignore_errors=True)
        tmp_path.mkdir()
        text = f"{a}={other}\n{b}={other}\n"
        if "REAL" not in b:
            text += "FSVA_WORKER_KEY_REAL=" + "f" * 48 + "\n"
        else:
            text += "FSVA_DISPATCHER_KEY=" + "9" * 48 + "\n"
        p = _init_env(tmp_path, text)
        out = (p.stdout + p.stderr).decode()
        assert p.returncode != 0 and a in out and b in out, out
        assert other not in out  # names only, never a value
        assert not (tmp_path / "roster.json").exists()


def test_init_env_refuses_a_key_with_characters_the_env_example_forbids(tmp_path: Path) -> None:
    good = "a" * 48
    for bad in ('"' + "b" * 48 + '"', "b" * 24 + " " + "b" * 24, "b" * 47 + "\r", "b" * 47 + "/"):
        shutil.rmtree(tmp_path, ignore_errors=True)
        tmp_path.mkdir()
        p = _init_env(tmp_path, f"FSVA_WORKER_KEY_FAKE={bad}\nFSVA_WORKER_KEY_REAL={good}\n")
        out = (p.stdout + p.stderr).decode()
        assert p.returncode != 0 and "FSVA_WORKER_KEY_FAKE" in out, (bad, out)
        assert not (tmp_path / "roster.json").exists()


def test_init_env_adds_a_key_to_an_env_that_has_no_final_newline(tmp_path: Path) -> None:
    assert _init_env(tmp_path, "FSVA_BIND_IP=10.1.2.3").returncode == 0  # no newline at the end of the file
    env = _env(tmp_path)
    assert env["FSVA_BIND_IP"] == "10.1.2.3"  # the new line did not glue onto it
    assert re.fullmatch(r"[0-9a-f]{48}", env["FSVA_WORKER_KEY_FAKE"])


def test_every_secret_in_env_example_is_in_both_leak_lists() -> None:
    names = re.findall(r"^(FSVA_\w*(?:KEY|TOKEN|PASSWORD)\w*)=$", (ROOT / ".env.example").read_text(), re.M)
    assert len(names) >= 6
    for tool in ("leak_scan.py", "verify_live.py"):
        text = (ROOT / "tools" / tool).read_text()
        assert [n for n in names if f'"{n}"' not in text] == [], tool


def test_the_dispatcher_entry_point_never_imports_the_test_roster() -> None:
    assert "open_roster" not in (ROOT / "src" / "fsva" / "dispatcher" / "main.py").read_text()
    for p in (ROOT / "src" / "fsva" / "dispatcher").glob("*.py"):
        assert "fsva.testing" not in p.read_text(), p.name


def test_a_refused_init_env_run_still_says_it_added_the_missing_keys_to_env_first(tmp_path: Path) -> None:
    p = _init_env(tmp_path, 'FSVA_DISPATCHER_KEY="' + "a" * 48 + '"\n')
    out = (p.stdout + p.stderr).decode()
    assert p.returncode != 0 and "FSVA_DISPATCHER_KEY" in out
    assert "already added" in out and "FSVA_WORKER_KEY_FAKE" in (tmp_path / ".env").read_text()
