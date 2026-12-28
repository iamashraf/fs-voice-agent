"""make leak-scan: do FreeSWITCH events and logs show the secrets fsva puts through FreeSWITCH?

Brings the compose stack up with fake providers (as verify_live does), places a scripted call on ext 5000 and on
ext 5002, and captures what FreeSWITCH says during them:
  esl:<event name>, esl:log  every event and DEBUG log line, over an inbound Event Socket client run inside the
                             freeswitch container (the socket listens on its loopback only; the password stays there)
  log:<service>              the container logs at the default level; log:<service>@debug a second pass with the
                             FreeSWITCH console at loglevel debug (set back to info afterwards)
Then it scans the capture with fsva.leakscan. Exit 1 on any hit (RED), 2 if the capture was blind, 0 if clean.
Captured data is held in memory only. Output names needles, forms and sources, never a value.
"""

from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Mapping
from types import ModuleType

from fsva.leakscan import Blind, scan

SECRET_NAMES = (
    "FSVA_DISPATCHER_KEY",
    "FSVA_ESL_KEY",
    "FSVA_ESL_PASSWORD",
    "FSVA_WORKER_TOKEN",
    "FSVA_WORKER_KEY_FAKE",
    "FSVA_WORKER_KEY_REAL",
)
SERVICES = ("freeswitch", "dispatcher", "worker", "kamailio")
# Runs in the freeswitch container (perl is there, python is not). Relays the raw Event Socket stream to stdout and
# plants the canary once: an API argument that sets a channel variable. Exits when stdin closes.
PERL = r"""
use strict; use IO::Socket::INET; use IO::Select;
my $canary = shift; my $pw = $ENV{FSVA_ESL_PASSWORD};
my $s = IO::Socket::INET->new(PeerAddr => '127.0.0.1:8021', Timeout => 5) or die "connect failed\n";
binmode STDOUT; binmode $s; $| = 1;
sub cmd { syswrite($s, "$_[0]\n\n") }
my $sel = IO::Select->new($s, \*STDIN); my ($state, $tail) = (0, '');
while (1) {
  for my $fh ($sel->can_read) {
    exit 0 if fileno($fh) == fileno(STDIN);
    my $n = sysread($s, my $chunk, 65536); exit 0 unless $n;
    syswrite(STDOUT, $chunk); $tail .= $chunk;
    if ($state == 0 && $tail =~ /auth\/request/) { cmd("auth $pw"); $state = 1; $tail = '' }
    elsif ($state == 1 && $tail =~ /Reply-Text: \+OK accepted/) { cmd("event plain ALL"); cmd("log debug"); $state = 2; $tail = '' }
    elsif ($state == 2 && $tail =~ /Unique-ID: ([0-9a-f-]{36})/) { cmd("api uuid_setvar $1 leakscan_canary $canary"); $state = 3 }
    $tail = substr($tail, -4096) if length($tail) > 8192;
  }
}
"""
BEARER = re.compile(rb"Bearer(?:%20|\+| )+([A-Za-z0-9_.~-]{16,})")


def split_frames(data: bytes) -> dict[str, bytes]:
    """Event Socket stream -> one blob per event name (esl:API, esl:CHANNEL_EXECUTE, ...), bytes kept as sent."""
    out: dict[str, bytearray] = defaultdict(bytearray)
    i = 0
    while i < len(data):
        j = data.find(b"\n\n", i)
        if j < 0:
            break
        head = data[i:j]
        n = re.search(rb"^Content-Length: (\d+)", head, re.M)
        end = j + 2 + (int(n.group(1)) if n else 0)
        body = data[j + 2 : end]
        c = re.search(rb"^Content-Type: (\S+)", head, re.M)
        ctype = c.group(1) if c else b""
        ev = re.search(rb"^Event-Name: (\S+)", body, re.M)
        if ctype == b"text/event-plain" and ev:
            name = "esl:" + ev.group(1).decode()
        else:
            name = "esl:log" if ctype == b"log/data" or ctype == b"text/log-data" else "esl:other"
        out[name] += data[i:end]
        i = end
    out["esl:unparsed-tail"] += data[i:]
    return {k: bytes(v) for k, v in out.items() if v}


def call_tokens(blobs: Mapping[str, bytes | str]) -> dict[str, str]:
    """Worker tokens as the capture shows them: the value after 'Bearer'. Not independent of what it scans, see docs/security.md."""
    found: list[str] = []
    for b in blobs.values():
        for m in BEARER.finditer(b if isinstance(b, bytes) else b.encode()):
            if (t := m.group(1).decode()) not in found:
                found.append(t)
    return {f"call_token_{i}": t for i, t in enumerate(found, 1)}


def main() -> int:
    import verify_live as vl  # lazy: it looks for a container engine when imported

    keep = "--keep" in sys.argv
    vl.run(["scripts/init_env.sh"], check=True)
    try:
        if vl.compose("up", "-d", "--build", timeout=1800).returncode:
            return fail("stack did not start")
        if not vl.wait_healthy(["freeswitch", "dispatcher", "worker", "kamailio"]):
            return fail("stack not healthy")
        time.sleep(3)  # the worker registers with the dispatcher a moment after it is healthy
        return run_scan(vl)
    finally:
        if not keep:
            vl.compose("down", "--remove-orphans")


def fail(msg: str) -> int:
    print(f"leak-scan: {msg}")
    return 3


def fs_exec(vl: ModuleType, *args: str, stdin: int | None = None) -> subprocess.Popen[bytes]:
    cid = vl.compose("ps", "-q", "freeswitch").stdout.split()[0]
    return subprocess.Popen(
        [vl.ENGINE, "exec", "-i", cid, *args], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )


def container_secrets(vl: ModuleType) -> dict[str, str]:
    env = fs_exec(vl, "env").communicate()[0].decode()
    kv = dict(line.partition("=")[::2] for line in env.splitlines())
    return {n: kv[n] for n in SECRET_NAMES if kv.get(n)}


def set_console_level(vl: ModuleType, level: str) -> None:
    cmd = f'fs_cli -p "$FSVA_ESL_PASSWORD" -x "console loglevel {level}"'
    out = fs_exec(vl, "sh", "-c", cmd).communicate()[0].decode()
    print(f"console loglevel {level}: {'ok' if '+OK' in out else 'FAILED'}")


def service_logs(vl: ModuleType) -> dict[str, str]:
    return {s: vl.logs(s) for s in SERVICES}


def place_calls(vl: ModuleType) -> None:
    for ext in vl.BOTH:
        res = vl.call("conversation", ext=ext)
        print(f"call on ext {ext}: {'answered' if res.get('call answered') else 'NOT ANSWERED'}")


def run_scan(vl: ModuleType) -> int:
    secrets = container_secrets(vl)
    canary = "leakscan-canary-" + uuid.uuid4().hex
    cap = fs_exec(vl, "perl", "-e", PERL, canary, stdin=subprocess.PIPE)
    raw = bytearray()
    reader = threading.Thread(
        target=lambda: [raw.extend(c) for c in iter(lambda: cap.stdout.read1(65536), b"")], daemon=True
    )  # type: ignore[union-attr]
    reader.start()
    for _ in range(30):
        if raw.count(b"Reply-Text: +OK") >= 3:
            break
        time.sleep(0.5)
    else:
        return fail("event socket capture did not start")
    print(f"capturing; needles: {', '.join(sorted(secrets))}")
    place_calls(vl)
    info = service_logs(vl)
    set_console_level(vl, "debug")
    try:
        place_calls(vl)
        after = service_logs(vl)
    finally:
        set_console_level(vl, "info")
    time.sleep(1)
    assert cap.stdin is not None
    cap.stdin.close()
    reader.join(10)
    blobs: dict[str, bytes | str] = {**split_frames(bytes(raw))}
    for s in SERVICES:
        blobs[f"log:{s}"] = info[s]
        blobs[f"log:{s}@debug"] = after[s][len(info[s]) :]
    return verdict(blobs, secrets, canary)


def verdict(blobs: dict[str, bytes | str], secrets: dict[str, str], canary: str) -> int:
    needles = {**secrets, **call_tokens(blobs)}
    dbg = blobs.get("log:freeswitch@debug", "")
    n_dbg = dbg.count("[DEBUG]") if isinstance(dbg, str) else 0
    print(f"DEBUG lines in log:freeswitch@debug: {n_dbg} (0: the console debug pass saw no debug output)")
    print(
        "log bytes: " + ", ".join(f"{k}={len(v)}" for k, v in sorted(blobs.items()) if k.startswith("log:"))
    )
    print(f"blobs: {len(blobs)}, bytes: {sum(len(b) for b in blobs.values())}, needles: {len(needles)}")
    try:
        hits = scan(blobs, needles, canaries={"canary": canary})
    except Blind as e:
        print(f"BLIND: {e}")  # the message names the canary, never its value
        return 2
    print("canary seen in raw capture: yes")
    for h in sorted(hits, key=lambda h: (h.needle, h.form, h.source)):
        print(f"LEAK  {h.needle}  {h.form}  {h.source}")
    print(f"{'RED' if hits else 'CLEAN'}: {len(hits)} hit(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
