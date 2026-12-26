"""make verify-live: bring up the compose stack, place real SIP calls, check the result, bring it down.

Needs only podman (or docker) with compose. The caller runs inside the compose network.
Checks: a call through Kamailio from the host answers and reaches the worker, a spoken question gets an answer, a barge-in cuts the answer, and with the worker stopped
or killed mid-call the caller is sent to the fallback tone. Exit 0 only if every row passes.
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

ROOT = __file__.rsplit("/tools/", 1)[0]
rows: list[tuple[str, bool, str]] = []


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


def call(scenario: str, label: str, timeout_s: float = 20) -> dict[str, bool]:
    p = compose(
        "--profile", "test", "run", "--rm", "-T", "caller", "python", "tools/sip_call.py",
        "--target", "freeswitch:5080", "--scenario", scenario, "--timeout", str(timeout_s),
    )  # fmt: skip
    print(p.stdout + p.stderr, end="")
    m = re.search(r"^RESULT (\{.*\})$", p.stdout, re.M)
    res: dict[str, bool] = json.loads(m.group(1)) if m else {"caller ran": False}
    for name, ok in res.items():
        row(f"{label}: {name}", ok)
    return res


def call_via_kamailio() -> None:
    """Dial 127.0.0.1:5060 from the host, as a softphone would: Kamailio relays to FreeSWITCH, media uses the published RTP range."""
    p = subprocess.run(
        [sys.executable, "tools/sip_call.py", "--target", "127.0.0.1:5060", "--scenario", "conversation"],
        cwd=ROOT, capture_output=True, text=True, timeout=90, env=ENV,
    )  # fmt: skip
    print(p.stdout + p.stderr, end="")
    m = re.search(r"^RESULT (\{.*\})$", p.stdout, re.M)
    res: dict[str, bool] = json.loads(m.group(1)) if m else {"caller ran": False}
    for name in ("call answered", "greeting audible", "reply audible"):
        row(f"via kamailio: {name}", res.get(name, False))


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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="leave the stack running afterwards")
    a = ap.parse_args()
    run(["scripts/init_env.sh"], check=True)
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

        call("conversation", "call")
        w = logs("worker")
        row("worker log: call_started", bool(events(w, "call_started")))
        row("worker log: audio_heard_ms on a turn", any("audio_heard_ms" in e for e in events(w, "turn")))
        row("worker log: interruption (barge-in)", bool(events(w, "interruption")))

        started = len(events(logs("worker"), "call_started"))
        call_via_kamailio()
        row("via kamailio: worker log: call_started", len(events(logs("worker"), "call_started")) > started)

        compose("stop", "worker")
        call("wait-end", "fallback, worker stopped", 15)

        compose("start", "worker")
        wait_healthy(["worker"])
        time.sleep(3)
        killer = subprocess.Popen(
            [*COMPOSE, "--profile", "test", "run", "--rm", "-T", "caller", "python", "tools/sip_call.py",
             "--target", "freeswitch:5080", "--scenario", "wait-end", "--timeout", "40"],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=ENV,
        )  # fmt: skip
        time.sleep(8)  # call is up and the greeting has played
        compose("kill", "worker")
        out = killer.communicate(timeout=90)[0]
        print(out, end="")
        m = re.search(r"^RESULT (\{.*\})$", out, re.M)
        res = json.loads(m.group(1)) if m else {"caller ran": False}
        for name, ok in res.items():
            row(f"fallback, worker killed mid-call: {name}", ok)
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
