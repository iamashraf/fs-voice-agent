"""fsva-dispatcher: run the dispatcher. Config from env (secrets never from files in the repo)."""

from __future__ import annotations

import os

from aiohttp import web

from fsva.dispatcher.server import Dispatcher
from fsva.metrics.log import setup_logging


def main() -> None:
    setup_logging(os.environ.get("FSVA_LOG_FILE"))
    key = os.environ.get("FSVA_DISPATCHER_KEY", "")
    if not key:
        raise SystemExit("set FSVA_DISPATCHER_KEY")
    host = os.environ.get("FSVA_DISPATCHER_HOST", "127.0.0.1")
    port = int(os.environ.get("FSVA_DISPATCHER_PORT", "8780"))
    web.run_app(Dispatcher(key).app(), host=host, port=port, print=None)


if __name__ == "__main__":
    main()
