"""A fake FreeSWITCH for verify-live: connect to the dispatcher's ESL port, answer `connect` with a chosen key, report what comes back.

Run it on the compose network: python tools/esl_probe.py --host dispatcher --port 8022 --key WRONG
A listener that checks the key sends nothing and closes. Prints one RESULT line. Never prints the key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys


async def probe(host: str, port: int, key: str | None, wait_s: float = 5.0) -> dict[str, bool]:
    r, w = await asyncio.open_connection(host, port)
    got = b""
    closed = False
    try:
        await asyncio.wait_for(r.readuntil(b"connect\n\n"), wait_s)
        var = "" if key is None else f"variable_fsva_esl_key: {key}\n"
        w.write(
            f"Content-Type: command/reply\nReply-Text: +OK\nUnique-ID: probe-call\nvariable_fsva_agent: support\n{var}\n".encode()
        )
        await w.drain()
        while chunk := await asyncio.wait_for(r.read(65536), wait_s):
            got += chunk
        closed = True
    except TimeoutError:
        pass
    finally:
        w.close()
    return {"server sent nothing": got == b"", "server closed the connection": closed}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="dispatcher")
    ap.add_argument("--port", type=int, default=8022)
    ap.add_argument("--key", help="omit to send no key at all")
    a = ap.parse_args()
    res = asyncio.run(probe(a.host, a.port, a.key))
    print("RESULT " + json.dumps(res))
    return 0 if all(res.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
