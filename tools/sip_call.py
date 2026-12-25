"""A tiny SIP + RTP caller for testing the agent end to end. Standard library plus numpy.

It sends an INVITE with no authentication, answers with PCMU audio, records what comes back and
checks it. Run it inside the compose network (make verify-live) or from the host:

    uv run python tools/sip_call.py --target 127.0.0.1:5080 --scenario conversation

Scenarios: conversation (greeting, question, barge-in, second answer), ask (play each --wav after the
agent goes quiet, no barge-in), wait-end (stay on the line and report how the call ends and what was
heard; used for the fallback checks).
Caller speech is a generated 300 Hz tone unless --wav gives 8 kHz mono 16-bit WAVs (conversation uses
the first as the question and the second as the barge-in). --save writes what the agent sent to a WAV.
Exit 0 only if every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import socket
import struct
import sys
import time
import uuid
import wave

import numpy as np

from fsva.audio import mulaw_decode, mulaw_encode

RATE, FRAME = 8000, 160  # 20 ms of PCMU
AUDIBLE_RMS = 300.0  # the agent tone is about 2100; line silence is 0


def tone(ms: int, freq: float = 300.0, amp: float = 6000.0) -> bytes:
    n = RATE * ms // 1000
    return (amp * np.sin(2 * np.pi * freq * np.arange(n) / RATE)).astype("<i2").tobytes()


def load_wav(path: str) -> bytes:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
            raise SystemExit(f"{path}: need an 8 kHz mono 16-bit WAV")
        return w.readframes(w.getnframes())


def save_wav(path: str, pcm: bytes) -> None:
    """Silence is not in the file: FreeSWITCH sends no packets while the agent is quiet."""
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)


def runs(pkts: list[tuple[float, float]], gap_s: float = 0.3) -> list[tuple[float, float]]:
    """Stretches of audible packets as (start, end) arrival times, joined across gaps shorter than gap_s.

    FreeSWITCH sends no packets while the agent is silent, so time is read from arrival, not packet count.
    """
    out: list[list[float]] = []
    for t, v in pkts:
        if v < AUDIBLE_RMS:
            continue
        if out and t - out[-1][1] <= gap_s:
            out[-1][1] = t
        else:
            out.append([t, t])
    return [(a, b + 0.02) for a, b in out]


def has_freq(pcm: bytes, hz: float) -> bool:
    """True if hz holds over 10% of the signal power (tells the fallback tone from the greeting)."""
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if x.size < RATE // 4:
        return False
    power = np.abs(np.fft.rfft(x * np.hanning(x.size))) ** 2
    k = round(hz * x.size / RATE)
    return bool(power[max(0, k - 3) : k + 4].sum() > 0.1 * power.sum())


class Call:
    def __init__(self, target: str, ext: str):
        host, _, port = target.partition(":")
        self.remote = (socket.gethostbyname(host), int(port or 5080))
        self.ext = ext
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(self.remote)
        self.ip = probe.getsockname()[0]
        probe.close()
        self.sip = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sip.bind(("0.0.0.0", 0))
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp.bind(("0.0.0.0", random.randrange(20000, 30000, 2)))
        self.sip.setblocking(False)
        self.rtp.setblocking(False)
        self.call_id = uuid.uuid4().hex
        self.tag = uuid.uuid4().hex[:8]
        self.to_tag = ""
        self.req_uri = (
            f"sip:{ext}@{self.remote[0]}:{self.remote[1]}"  # becomes the peer Contact after the 200
        )
        self.route: list[str] = []  # Record-Route of the 200, in the order a proxy in the path expects
        self.media: tuple[str, int] | None = None
        self.answered = asyncio.Event()
        self.ended = asyncio.Event()  # remote BYE or we hung up
        self.remote_bye = False
        self.fail: str | None = None
        self.t0 = 0.0
        self.pkts: list[tuple[float, float]] = []  # (arrival time, rms) per received 20 ms packet
        self.heard = bytearray()
        self._send_q = bytearray()
        self._seq = 0

    @property
    def now_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    def say(self, pcm: bytes) -> None:
        self._send_q += pcm

    def _msg(self, start: str, headers: list[str], body: str = "") -> bytes:
        h = [start, *headers, f"Content-Length: {len(body)}", "", body]
        return "\r\n".join(h).encode()

    def _common(self, cseq: int, method: str) -> list[str]:
        to = f"<sip:{self.ext}@{self.remote[0]}:{self.remote[1]}>" + (
            f";tag={self.to_tag}" if self.to_tag else ""
        )
        return [
            f"Via: SIP/2.0/UDP {self.ip}:{self.sip.getsockname()[1]};rport;branch=z9hG4bK{uuid.uuid4().hex[:12]}",
            "Max-Forwards: 70",
            f"From: <sip:caller@{self.ip}>;tag={self.tag}",
            f"To: {to}",
            f"Call-ID: {self.call_id}",
            f"CSeq: {cseq} {method}",
            f"Contact: <sip:caller@{self.ip}:{self.sip.getsockname()[1]}>",
            *([f"Route: {r}" for r in self.route] if method != "INVITE" else []),
        ]

    async def invite(self) -> None:
        loop = asyncio.get_running_loop()
        sdp = (
            f"v=0\r\no=- 1 1 IN IP4 {self.ip}\r\ns=-\r\nc=IN IP4 {self.ip}\r\nt=0 0\r\n"
            f"m=audio {self.rtp.getsockname()[1]} RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=ptime:20\r\n"
        )
        pkt = self._msg(
            f"INVITE sip:{self.ext}@{self.remote[0]}:{self.remote[1]} SIP/2.0",
            [*self._common(1, "INVITE"), "Content-Type: application/sdp"],
            sdp,
        )
        self.t0 = time.monotonic()
        for _ in range(3):  # UDP: resend the INVITE until something answers
            await loop.sock_sendto(self.sip, pkt, self.remote)
            try:
                await asyncio.wait_for(self.answered.wait(), 2.0)
                return
            except TimeoutError:
                if self.fail:
                    return
        self.fail = self.fail or "no answer to INVITE (is FreeSWITCH reachable? see docs/real-call.md)"

    def _on_sip(self, data: bytes) -> bytes | None:
        text = data.decode(errors="replace")
        first = text.split("\r\n", 1)[0]
        if first.startswith("SIP/2.0 "):
            code = int(first.split()[1])
            if code < 200:
                return None
            if code == 200 and "INVITE" in text.split("CSeq:", 1)[-1].split("\r\n", 1)[0]:
                m = re.search(r"^To:.*;tag=([^;>\r\s]+)", text, re.M | re.I)
                self.to_tag = m.group(1) if m else ""
                ct = re.search(r"^(?:Contact|m):.*?<([^>]+)>", text, re.M | re.I)
                self.req_uri = ct.group(1) if ct else self.req_uri
                self.route = re.findall(
                    r"^Record-Route:\s*(.+?)\s*$", text, re.M | re.I
                )  # sent through Kamailio
                c = re.search(r"^c=IN IP4 (\S+)", text, re.M)
                p = re.search(r"^m=audio (\d+)", text, re.M)
                if c and p:
                    self.media = (c.group(1), int(p.group(1)))
                self.answered.set()
                return self._msg(f"ACK {self.req_uri} SIP/2.0", self._common(1, "ACK"))
            if code >= 300:
                self.fail = f"INVITE refused: {first}"
                self.answered.set()
            return None
        if first.startswith("BYE "):
            self.remote_bye = True
            self.ended.set()
            keep = [ln for ln in text.split("\r\n") if re.match(r"(Via|From|To|Call-ID|CSeq):", ln, re.I)]
            return self._msg("SIP/2.0 200 OK", keep)
        return None

    async def run_io(self) -> None:
        loop = asyncio.get_running_loop()

        async def sip_loop() -> None:
            while True:
                data, _ = await loop.sock_recvfrom(self.sip, 65535)
                reply = self._on_sip(data)
                if reply:
                    await loop.sock_sendto(self.sip, reply, self.remote)

        async def rtp_in() -> None:
            while True:
                data, _ = await loop.sock_recvfrom(self.rtp, 65535)
                if len(data) > 12 and data[1] & 0x7F == 0:
                    pcm = mulaw_decode(data[12:])
                    self.heard += pcm
                    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
                    self.pkts.append((time.monotonic(), float(np.sqrt(np.mean(x * x)))))

        async def rtp_out() -> None:
            await self.answered.wait()
            ts, nxt = 0, loop.time()
            while not self.ended.is_set():
                nxt += 0.02
                await asyncio.sleep(max(0.0, nxt - loop.time()))
                chunk = bytes(self._send_q[: FRAME * 2]).ljust(FRAME * 2, b"\x00")
                del self._send_q[: FRAME * 2]
                hdr = struct.pack("!BBHII", 0x80, 0, self._seq & 0xFFFF, ts & 0xFFFFFFFF, 0x46535641)
                self._seq, ts = self._seq + 1, ts + FRAME
                if self.media:
                    await loop.sock_sendto(self.rtp, hdr + mulaw_encode(chunk), self.media)

        self._tasks = [asyncio.create_task(f()) for f in (sip_loop, rtp_in, rtp_out)]

    async def bye(self) -> None:
        if self.answered.is_set() and not self.remote_bye and not self.fail:
            loop = asyncio.get_running_loop()
            pkt = self._msg(f"BYE {self.req_uri} SIP/2.0", self._common(2, "BYE"))
            await loop.sock_sendto(self.sip, pkt, self.remote)
            await asyncio.sleep(0.3)
        self.ended.set()
        for t in self._tasks:
            t.cancel()
        self.sip.close()
        self.rtp.close()

    async def wait_for(self, pred, timeout_s: float) -> bool:  # type: ignore[no-untyped-def]
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            if pred():
                return True
            if self.ended.is_set():
                return pred()
            await asyncio.sleep(0.02)
        return pred()


def audible_ms(call: Call, since: float = 0.0) -> int:
    return sum(1 for t, v in call.pkts if t >= since and v >= AUDIBLE_RMS) * 20


def last_audible(call: Call) -> float:
    return max((t for t, v in call.pkts if v >= AUDIBLE_RMS), default=0.0)


async def conversation(
    call: Call, checks: dict[str, tuple[bool, str]], speech: list[bytes], reply_s: float
) -> None:
    ok = await call.wait_for(lambda: audible_ms(call) >= 800, reply_s)
    checks["greeting audible"] = (ok, f"{audible_ms(call)} ms of agent audio after answer")
    if not ok:
        return
    await call.wait_for(lambda: time.monotonic() - last_audible(call) > 0.5, 5)
    t_q = time.monotonic()
    call.say(speech[0] if speech else tone(1200))
    got = await call.wait_for(lambda: audible_ms(call, t_q) >= 1000, reply_s)
    checks["reply audible"] = (got, f"{audible_ms(call, t_q)} ms of agent audio after the question")
    if not got:
        return
    # The reply has played for 1 s and the barge guard is 0.5 s: talk over it.
    start = next(t for t, v in call.pkts if t >= t_q and v >= AUDIBLE_RMS)
    await call.wait_for(lambda: time.monotonic() >= start + 1.0, 3)
    t_b = time.monotonic()
    call.say(speech[1] if len(speech) > 1 else tone(1000))
    await call.wait_for(lambda: call.ended.is_set(), reply_s if speech else 6)
    spans = [r for r in runs(call.pkts) if r[1] > start]
    cut = next((r for r in spans if r[0] <= t_b <= r[1] + 0.1), None)
    cut_ok = cut is not None and cut[1] - t_b <= 1.2  # silent within 1.2 s of the barge
    checks["barge-in cut the reply"] = (
        cut_ok,
        f"reply ran {int(((cut or (0, 0))[1] - start) * 1000)} ms; "
        f"audio stopped {int(((cut or (0, 0))[1] - t_b) * 1000)} ms after the caller spoke",
    )
    after = [r for r in spans if r[0] > t_b + 0.1 and r[1] - r[0] >= 0.8]
    checks["answer after barge-in"] = (
        bool(after),
        f"{len(after)} later stretch(es) of agent audio >= 800 ms",
    )


async def ask(call: Call, checks: dict[str, tuple[bool, str]], speech: list[bytes], reply_s: float) -> None:
    ok = await call.wait_for(lambda: audible_ms(call) >= 800, reply_s)
    checks["greeting audible"] = (ok, f"{audible_ms(call)} ms of agent audio after answer")
    for i, pcm in enumerate(speech, 1):
        await call.wait_for(lambda: time.monotonic() - last_audible(call) > 1.5, 30)
        if call.ended.is_set():
            return
        t = time.monotonic()
        done = t + len(pcm) / (2 * RATE)  # when the caller stops talking
        call.say(pcm)
        got = await call.wait_for(lambda d=done: last_audible(call) > d, len(pcm) / (2 * RATE) + reply_s)
        if got:  # let the reply finish before reading how long it was
            await call.wait_for(lambda: time.monotonic() - last_audible(call) > 1.5, 30)
        checks[f"reply {i} audible"] = (
            got,
            f"{audible_ms(call, done)} ms of agent audio after utterance {i}",
        )
        if not got:
            return


async def wait_end(call: Call, checks: dict[str, tuple[bool, str]], timeout_s: float) -> None:
    await call.wait_for(lambda: call.remote_bye, timeout_s)
    pcm = bytes(call.heard)[-RATE * 2 * 6 // 10 :]  # the last 0.6 s of audio: the fallback tone ends the call
    checks["call ended by FreeSWITCH"] = (call.remote_bye, f"remote BYE after {call.now_ms} ms")
    checks["fallback tone heard"] = (
        has_freq(pcm, 620.0),
        f"{audible_ms(call)} ms of audio; last 0.6 s holds the 620 Hz tone",
    )


async def main_async(a: argparse.Namespace) -> int:
    call = Call(a.target, a.ext)
    checks: dict[str, tuple[bool, str]] = {}
    await call.run_io()
    await call.invite()
    if call.fail:
        checks["call answered"] = (False, call.fail)
    else:
        checks["call answered"] = (True, f"media {call.media}")
        speech = [load_wav(p) for p in a.wav]
        if a.scenario == "conversation":
            await conversation(call, checks, speech, a.reply_timeout)
        elif a.scenario == "ask":
            await ask(call, checks, speech, a.reply_timeout)
        else:
            await wait_end(call, checks, a.timeout)
    await call.bye()
    if a.save:
        save_wav(a.save, bytes(call.heard))
    for name, (ok, why) in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {why}", flush=True)
    print("RESULT " + json.dumps({k: v[0] for k, v in checks.items()}), flush=True)
    return 0 if checks and all(v[0] for v in checks.values()) else 1


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", default="127.0.0.1:5080", help="host:port of the SIP profile")
    p.add_argument("--ext", default="5000")
    p.add_argument("--scenario", choices=["conversation", "ask", "wait-end"], default="conversation")
    p.add_argument("--wav", action="append", default=[], help="caller speech, 8 kHz mono 16-bit; repeatable")
    p.add_argument("--save", help="write the agent audio heard to this WAV")
    p.add_argument(
        "--reply-timeout", type=float, default=12.0, help="seconds to wait for the greeting and each reply"
    )
    p.add_argument(
        "--timeout", type=float, default=15.0, help="wait-end: seconds to wait for the remote hangup"
    )
    sys.exit(asyncio.run(main_async(p.parse_args())))


if __name__ == "__main__":
    main()
