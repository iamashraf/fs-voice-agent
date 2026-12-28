"""make verify-live: bring up the compose stack, place real SIP calls, check the result, bring it down.

Needs only podman (or docker) with compose. The caller runs inside the compose network.
Every real-call scenario runs on ext 5000 (fsva_place.lua) and on ext 5002 (the dispatcher's ESL server): see SCENARIOS.
Three more run on 5002 only, because they are about the ESL key and port. One PASS or FAIL line per (scenario, extension).
Exit 0 only if every row passes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = __file__.rsplit("/tools/", 1)[0]
rows: list[tuple[str, bool, str]] = []
LUA_EXT, ESL_EXT = (
    "5000",
    "5002",
)  # the two ways to place a call: fsva_place.lua and the dispatcher's ESL server
BOTH = (LUA_EXT, ESL_EXT)
WRONG_KEY = "wrong-key-for-verify-live"
NOT_COVERED = (
    "direct mode (ext 5001, one fixed worker URL): the fake stack sets none, and it is neither placement path"
)


def row(name: str, ok: bool, detail: str = "") -> bool:
    rows.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)
    return ok


def engine() -> str:
    for e in (os.environ.get("FSVA_ENGINE"), "podman", "docker"):
        if e and shutil.which(e):
            return e
    sys.exit("neither podman nor docker found")


ENGINE = engine()
COMPOSE = [ENGINE, "compose"]
# PODMAN_COMPOSE_WARNING_LOGS hides the "external compose provider" banner. COMPOSE_PROFILES is forced to fake:
# with "real" in .env there is no "worker" service, and this check uses the scripted providers anyway.
# "kamailio" adds the SIP front used by the through-Kamailio calls.
ENV = {**os.environ, "PODMAN_COMPOSE_WARNING_LOGS": "false", "COMPOSE_PROFILES": "fake,kamailio"}


def run(args: list[str], timeout: float = 600, check: bool = False) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout, env=ENV)
    if check and p.returncode:
        sys.exit(f"{' '.join(args)} failed:\n{p.stdout[-2000:]}{p.stderr[-2000:]}")
    return p


def compose(*args: str, timeout: float = 600) -> subprocess.CompletedProcess[str]:
    return run([*COMPOSE, *args], timeout)


def health(service: str) -> str:
    cid = compose("ps", "-q", service).stdout.strip().splitlines()
    if not cid:
        return "absent"
    out = run([ENGINE, "inspect", "--format", "{{.State.Health.Status}}", cid[0]]).stdout.strip()
    return out or "none"


def wait_healthy(services: list[str], limit_s: float = 150) -> bool:
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if all(health(s) == "healthy" for s in services):
            return True
        time.sleep(2)
    return False


def recreate(service: str, **env: str) -> None:
    """Start or recreate one service with extra env (compose reads it for ${VAR} in compose.yaml), then wait for it."""
    subprocess.run(
        [*COMPOSE, "up", "-d", "--no-deps", service],
        cwd=ROOT, capture_output=True, text=True, timeout=300, env={**ENV, **env},
    )  # fmt: skip
    wait_healthy([service])
    time.sleep(3)  # the worker registers with the dispatcher a moment after it is healthy


def _result(out: str) -> dict[str, bool]:
    m = re.search(r"^RESULT (\{.*\})$", out, re.M)
    return dict(json.loads(m.group(1))) if m else {"caller ran": False}


def call(scenario: str, timeout_s: float = 20, ext: str = LUA_EXT) -> dict[str, bool]:
    p = compose(
        "--profile", "test", "run", "--rm", "-T", "caller", "python", "tools/sip_call.py",
        "--target", "freeswitch:5080", "--scenario", scenario, "--timeout", str(timeout_s), "--ext", ext,
    )  # fmt: skip
    print(p.stdout + p.stderr, end="")
    return _result(p.stdout)


def probe(key: str | None) -> dict[str, bool]:
    """A fake FreeSWITCH on the compose network connects to the ESL port with this key (None: no key)."""
    a = ["--key", key] if key is not None else []
    p = compose("--profile", "test", "run", "--rm", "-T", "caller", "python", "tools/esl_probe.py", *a)
    print(p.stdout + p.stderr, end="")
    return _result(p.stdout)


def verdict(scenario: str, ext: str, checks: dict[str, bool]) -> bool:
    bad = [n for n, ok in checks.items() if not ok]
    return row(
        f"{scenario} [ext {ext}]", not bad, "failed: " + "; ".join(bad) if bad else f"{len(checks)} checks"
    )


def call_via_kamailio(ext: str) -> dict[str, bool]:
    """Dial 127.0.0.1:5060 from the host, as a softphone would: Kamailio relays to FreeSWITCH, media uses the published RTP range."""
    p = subprocess.run(
        [sys.executable, "tools/sip_call.py", "--target", "127.0.0.1:5060", "--scenario", "conversation", "--ext", ext],
        cwd=ROOT, capture_output=True, text=True, timeout=90, env=ENV,
    )  # fmt: skip
    print(p.stdout + p.stderr, end="")
    res = _result(p.stdout)
    return {n: res.get(n, False) for n in ("call answered", "greeting audible", "reply audible")}


def kill_mid_call(ext: str) -> dict[str, bool]:
    killer = subprocess.Popen(
        [*COMPOSE, "--profile", "test", "run", "--rm", "-T", "caller", "python", "tools/sip_call.py",
         "--target", "freeswitch:5080", "--scenario", "wait-end", "--timeout", "40", "--ext", ext],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=ENV,
    )  # fmt: skip
    time.sleep(8)  # call is up and the greeting has played
    compose("kill", "worker")
    out = killer.communicate(timeout=90)[0]
    print(out, end="")
    return _result(out)


def logs(service: str) -> str:
    p = compose("logs", "--no-log-prefix", service)
    return p.stdout + p.stderr


def events(text: str, name: str) -> list[dict[str, object]]:
    out = []
    for line in text.splitlines():
        if f'"event":"{name}"' in line:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def n_events(service: str, name: str, **match: object) -> int:
    return sum(all(e.get(k) == v for k, v in match.items()) for e in events(logs(service), name))


def n_reasons(reason: str) -> int:
    return n_events("dispatcher", "reason", reason=reason)


def n_barge_ins() -> int:
    return n_events("worker", "interruption")


# --- scenarios: each runs once per extension in its exts -----------------------------------------------------


def conversation(ext: str) -> None:
    before = (
        n_events("worker", "call_started"),
        n_barge_ins(),
        sum("audio_heard_ms" in e for e in events(logs("worker"), "turn")),
    )
    res = call("conversation", ext=ext)
    after = (
        n_events("worker", "call_started"),
        n_barge_ins(),
        sum("audio_heard_ms" in e for e in events(logs("worker"), "turn")),
    )
    res |= {
        "worker log: call_started": after[0] > before[0],
        "worker log: interruption (barge-in)": after[1] > before[1],
        "worker log: audio_heard_ms on a turn": after[2] > before[2],
    }
    if ext == ESL_EXT:
        res["dispatcher placed it over ESL"] = n_events("dispatcher", "esl_connected") > 0
    verdict("answered call, greeting, conversation, barge-in", ext, res)


def via_kamailio(ext: str) -> None:
    started = n_events("worker", "call_started")
    res = call_via_kamailio(ext)
    res["worker log: call_started"] = n_events("worker", "call_started") > started
    verdict("via Kamailio", ext, res)


def busy_prepare() -> None:
    recreate("worker", FSVA_CAPACITY="0")  # registers with room for no call


def busy(ext: str) -> None:
    refused = n_reasons("NO_CAPACITY")  # both paths log this reason
    started = n_events("worker", "call_started")
    res = call("wait-end", 15, ext)
    res["dispatcher said NO_CAPACITY"] = n_reasons("NO_CAPACITY") > refused
    res["worker took no call"] = n_events("worker", "call_started") == started
    verdict("no capacity (busy)", ext, res)


def busy_cleanup() -> None:
    recreate("worker")


def worker_stopped_prepare() -> None:
    compose("stop", "worker")


def worker_stopped(ext: str) -> None:
    verdict("worker stopped", ext, call("wait-end", 15, ext))


def worker_killed(ext: str) -> None:
    recreate("worker")
    verdict("worker killed mid-call", ext, kill_mid_call(ext))


def key_scenario(label: str, key: str | None) -> Callable[[str], None]:
    def run(ext: str) -> None:
        rejected, connected = n_reasons("ESL_KEY_REJECTED"), n_events("dispatcher", "esl_connected")
        res = {f"probe: {n}": ok for n, ok in probe(key).items()}
        res["probe was refused and logged"] = n_reasons("ESL_KEY_REJECTED") == rejected + 1
        # The real call: FreeSWITCH itself sends this key (or none), so it must end in the fallback tone.
        recreate("freeswitch", FSVA_ESL_KEY=key or "")
        res |= call("wait-end", 15, ext)
        res["call was refused and logged"] = n_reasons("ESL_KEY_REJECTED") == rejected + 2
        res["no worker was reserved"] = n_events("dispatcher", "esl_connected") == connected
        verdict(label, ext, res)

    return run


def esl_port_prepare() -> None:
    recreate(
        "freeswitch", FSVA_ESL_PORT="1"
    )  # FreeSWITCH dials dispatcher:1; the dispatcher keeps its own port


def esl_port_unreachable(ext: str) -> None:
    verdict("ESL port unreachable", ext, call("wait-end", 15, ext))


def restore_freeswitch() -> None:
    recreate("freeswitch")


def dispatcher_stopped_prepare() -> None:
    compose("stop", "dispatcher")  # Lua cannot reach the HTTP API, and nothing listens on the ESL port


def dispatcher_stopped(ext: str) -> None:
    verdict("dispatcher stopped", ext, call("wait-end", 15, ext))


@dataclass(frozen=True)
class Scenario:
    name: str
    exts: tuple[str, ...]
    run: Callable[[str], None]
    prepare: Callable[[], None] | None = None  # once, before the first extension
    cleanup: Callable[[], None] | None = None  # once, after the last


SCENARIOS = [
    Scenario("answered call, greeting, conversation, barge-in", BOTH, conversation),
    Scenario("via Kamailio", BOTH, via_kamailio),
    Scenario("wrong key rejected", (ESL_EXT,), key_scenario("wrong key rejected", WRONG_KEY)),
    Scenario(
        "missing key rejected",
        (ESL_EXT,),
        key_scenario("missing key rejected", None),
        cleanup=restore_freeswitch,
    ),
    Scenario("ESL port unreachable", (ESL_EXT,), esl_port_unreachable, esl_port_prepare, restore_freeswitch),
    Scenario("no capacity (busy)", BOTH, busy, busy_prepare, busy_cleanup),
    Scenario("worker stopped", BOTH, worker_stopped, worker_stopped_prepare),
    Scenario("worker killed mid-call", BOTH, worker_killed),
    Scenario("dispatcher stopped", BOTH, dispatcher_stopped, dispatcher_stopped_prepare),
]


LEAK_NAMES = (
    "FSVA_ESL_PASSWORD",
    "FSVA_ESL_KEY",
    "FSVA_DISPATCHER_KEY",
    "FSVA_WORKER_TOKEN",
    "FSVA_WORKER_KEY_FAKE",
    "FSVA_WORKER_KEY_REAL",
)


def env_secrets() -> list[str]:
    """Values of the secrets in .env: none of them may show up in a service log."""
    out = []
    for line in (Path(ROOT) / ".env").read_text().splitlines():
        k, _, v = line.partition("=")
        if k in LEAK_NAMES and v:
            out.append(v)
    return [*out, WRONG_KEY]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="leave the stack running afterwards")
    a = ap.parse_args()
    run(["scripts/init_env.sh"], check=True)
    run(
        ["env", f"ENGINE={ENGINE}", "freeswitch/base/build.sh", "--if-missing", "3248"],
        timeout=3600,
        check=True,
    )
    print(f"engine: {ENGINE}; building and starting the stack", flush=True)
    try:
        up = compose("up", "-d", "--build", timeout=1800)
        if not row(
            "stack starts", up.returncode == 0, "" if up.returncode == 0 else up.stderr[-300:].strip()
        ):
            return report()
        services = ["freeswitch", "dispatcher", "worker", "kamailio"]
        healthy = wait_healthy(services)
        row(
            "freeswitch, dispatcher, worker, kamailio healthy",
            healthy,
            "" if healthy else str({s: health(s) for s in services}),
        )
        if not healthy:
            return report()
        time.sleep(3)  # the worker registers with the dispatcher a moment after it is healthy
        print(f"not covered: {NOT_COVERED}", flush=True)

        for s in SCENARIOS:
            if s.prepare:
                s.prepare()
            for ext in s.exts:
                s.run(ext)
            if s.cleanup:
                s.cleanup()
        secrets = env_secrets()
        text = "".join(logs(s) for s in ("freeswitch", "dispatcher", "worker"))
        row(
            "no key or token in any service log",
            not any(v in text for v in secrets),
            f"{len(secrets)} values",
        )
        return report()
    finally:
        if not a.keep:
            compose("down", "--remove-orphans")


def report() -> int:
    width = max(len(n) for n, _, _ in rows)
    print("\n" + "=" * (width + 12))
    for n, ok, d in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {n.ljust(width)}  {d}".rstrip())
    bad = [n for n, ok, _ in rows if not ok]
    print("=" * (width + 12))
    print(f"{len(rows) - len(bad)}/{len(rows)} passed")
    if bad:
        for s in ("freeswitch", "worker", "dispatcher"):
            print(f"--- last log lines: {s}")
            print("\n".join(logs(s).splitlines()[-25:]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
