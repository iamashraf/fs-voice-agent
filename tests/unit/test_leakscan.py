"""fsva.leakscan: find secrets in captured FreeSWITCH events and logs, in every form they travel in."""

import base64
from urllib.parse import quote

import pytest

from fsva.leakscan import Blind, Hit, scan

SECRET = "s3cret~Value.with-dash_9"  # 8+ chars with '~' and '.', so every form differs from raw
CANARY = "canary-0123456789abcdef"


def _b(text: str) -> bytes:
    return text.encode()


def _scan(blob: bytes | str, **kw: str) -> list[Hit]:
    return scan({"esl:API": blob, "log:seed": CANARY}, {"key": SECRET}, canaries={"canary": CANARY}, **kw)


def test_raw_form_is_found_with_its_source() -> None:
    assert _scan(f"API-Command-Argument: x {SECRET} y") == [Hit("key", "raw", "esl:API")]


def test_a_str_blob_and_a_bytes_blob_are_both_scanned() -> None:
    assert _scan(_b(f"a {SECRET}")) == _scan(f"a {SECRET}")


def test_mod_curl_style_url_encoding() -> None:
    # every byte that is not unreserved, as fsva_place.lua enc() does
    needle = "needle with spaces & more"
    hits = scan({"b": quote(needle, safe="-_.~"), "c": needle}, {"k": needle}, canaries={"c": needle})
    assert Hit("k", "url", "b") in hits


def test_full_percent_encoding_either_case() -> None:
    for fn in (str.upper, str.lower):
        full = fn("".join(f"%{b:02x}" for b in SECRET.encode()))
        assert _scan(f"v={full}") == [Hit("key", "url-full", "esl:API")]


@pytest.mark.parametrize("offset", [0, 1, 2])
def test_base64_at_any_alignment(offset: int) -> None:
    blob = base64.b64encode(b"x" * offset + SECRET.encode() + b"tail").decode()
    assert Hit("key", "base64", "esl:API") in _scan(blob)


@pytest.mark.parametrize("offset", [0, 1, 2])
def test_base64url_at_any_alignment(offset: int) -> None:
    secret = "ab??>>cd~~??>>ef"  # standard and urlsafe alphabets differ for this one
    blob = base64.urlsafe_b64encode(b"x" * offset + secret.encode() + b"tail").decode()
    hits = scan({"b": blob, "c": CANARY}, {"k": secret}, canaries={"c": CANARY})
    assert hits == [Hit("k", "base64url", "b")]


def test_needle_not_present_is_clean() -> None:
    assert _scan("nothing to see here") == []


def test_each_blob_is_a_separate_source() -> None:
    hits = scan(
        {"esl:A": SECRET, "esl:B": "no", "log:fs": f"x{SECRET}", "c": CANARY},
        {"key": SECRET},
        canaries={"c": CANARY},
    )
    assert sorted(h.source for h in hits) == ["esl:A", "log:fs"]


def test_short_needle_is_refused_without_echoing_it() -> None:
    with pytest.raises(ValueError, match="key") as e:
        scan({"a": "abcdefg"}, {"key": "abcdefg"})
    assert "abcdefg" not in str(e.value)


def test_short_canary_is_refused() -> None:
    with pytest.raises(ValueError):
        scan({"a": "x"}, {}, canaries={"c": "short"})


def test_no_blobs_is_blind() -> None:
    with pytest.raises(Blind):
        scan({}, {"key": SECRET})


def test_empty_blobs_are_blind() -> None:
    with pytest.raises(Blind):
        scan({"a": b"", "b": ""}, {"key": SECRET})


def test_canary_not_seen_is_blind_even_when_nothing_leaks() -> None:
    with pytest.raises(Blind, match="canary"):
        scan({"a": "some capture without the planted value"}, {"key": SECRET}, canaries={"canary": CANARY})


def test_canary_only_counts_in_raw_form() -> None:
    enc = base64.b64encode(CANARY.encode()).decode()
    with pytest.raises(Blind):
        scan({"a": enc}, {"key": SECRET}, canaries={"canary": CANARY})


def test_hit_repr_and_str_hold_no_value() -> None:
    (h,) = _scan(f"x {SECRET}")
    for text in (repr(h), str(h), repr([h]), f"{h}"):
        assert SECRET not in text
    assert not hasattr(h, "value")


def test_blind_message_holds_no_value() -> None:
    with pytest.raises(Blind) as e:
        scan({"a": "x"}, {}, canaries={"canary": CANARY})
    assert CANARY not in str(e.value)
