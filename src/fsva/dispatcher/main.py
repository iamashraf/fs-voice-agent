"""fsva-dispatcher: run the dispatcher. Config from env (secrets never from files in the repo)."""

from __future__ import annotations

import os
from collections.abc import Mapping

from aiohttp import web

from fsva.dispatcher.roster import Roster, RosterError
from fsva.dispatcher.server import Dispatcher
from fsva.metrics.log import setup_logging
from fsva.placement.serve import attach


def esl_settings(env: Mapping[str, str]) -> tuple[str, int, str] | None:
    """(host, port, key) for the ESL listener, None when it is off. A port without a key is an error: fail closed."""
    port = env.get("FSVA_ESL_PORT")  # off unless set: the Lua path (ext 5000) needs no ESL
    if not port:
        return None
    key = env.get("FSVA_ESL_KEY", "")
    if not key.strip():
        raise SystemExit(
            "FSVA_ESL_PORT is set but FSVA_ESL_KEY is not: refusing to start the ESL listener without a key"
        )
    return env.get("FSVA_ESL_BIND", "127.0.0.1"), int(port), key


def load_roster(env: Mapping[str, str]) -> Roster:
    """The worker roster from FSVA_WORKER_ROSTER. No roster, no start: there is no shared-key mode."""
    try:
        return Roster.from_file(env.get("FSVA_WORKER_ROSTER", "") or "/nonexistent")
    except RosterError as e:
        raise SystemExit(str(e)) from e


def check_keys(env: Mapping[str, str], roster: Roster) -> None:
    """The FreeSWITCH key must not also be a worker key: it would open both doors."""
    if roster.match(env.get("FSVA_DISPATCHER_KEY", "")) is not None:
        raise SystemExit("FSVA_DISPATCHER_KEY is also a worker key: one key must not open both doors")


def main() -> None:
    setup_logging(os.environ.get("FSVA_LOG_FILE"))
    key = os.environ.get("FSVA_DISPATCHER_KEY", "")
    if not key:
        raise SystemExit("set FSVA_DISPATCHER_KEY")
    host = os.environ.get("FSVA_DISPATCHER_HOST", "127.0.0.1")
    port = int(os.environ.get("FSVA_DISPATCHER_PORT", "8780"))
    roster = load_roster(os.environ)
    check_keys(os.environ, roster)
    d = Dispatcher(key, roster)
    app = d.app()
    esl = esl_settings(os.environ)
    if esl:
        attach(app, d, *esl)
    web.run_app(app, host=host, port=port, print=None)


if __name__ == "__main__":
    main()
