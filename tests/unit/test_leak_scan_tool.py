"""tools/leak_scan.py: the pure parts, with a made-up Event Socket stream."""

import importlib.util
from pathlib import Path
from types import ModuleType

CANARY = "canary-abcdef012345"
TOKEN = "tok_ABCDEFGHIJKLMNOP-1234"  # gitleaks:allow (made-up fixture)


def _tool() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "tools" / "leak_scan.py"
    spec = importlib.util.spec_from_file_location("leak_scan", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _frame(ctype: str, body: str) -> bytes:
    return f"Content-Length: {len(body)}\nContent-Type: {ctype}\n\n{body}".encode()


def test_frames_are_split_by_event_name_and_keep_their_bytes() -> None:
    api = _frame("text/event-plain", f"Event-Name: API\nAPI-Command-Argument: {CANARY}\n\n")
    ex = _frame("text/event-plain", "Event-Name: CHANNEL_EXECUTE\nvariable_x: 1\n\n")
    log = _frame("log/data", "a log line")
    blobs = _tool().split_frames(api + ex + api + log)
    assert blobs["esl:API"] == api + api
    assert blobs["esl:CHANNEL_EXECUTE"] == ex
    assert blobs["esl:log"] == log


def test_a_cut_off_last_frame_is_kept_not_dropped() -> None:
    blobs = _tool().split_frames(_frame("log/data", "x") + b"Content-Length: 99\nContent-Ty")
    assert b"Content-Ty" in blobs["esl:unparsed-tail"]


def test_tokens_after_bearer_are_found_once_each_in_any_encoding() -> None:
    blobs = {"a": f"EARSHOT_AUTH: Bearer {TOKEN}", "b": f"x=Bearer%20{TOKEN}&y=Bearer+other_token_ABCDEFGH"}
    assert sorted(_tool().call_tokens(blobs).values()) == sorted([TOKEN, "other_token_ABCDEFGH"])
