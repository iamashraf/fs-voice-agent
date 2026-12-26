"""FSVA_LOG_TRANSCRIPTS=1 writes caller words to the log: phone numbers, emails and long digit runs are masked."""

import logging

import pytest

from fsva.metrics.log import redact
from fsva.session.session import SessionSettings
from fsva.testing import make_rig


@pytest.mark.parametrize(
    "said, kept",
    [
        ("call me on 555 123 4567 please", "call me on [number] please"),
        ("my number is (555) 123-4567.", "my number is ([number]."),
        ("it is 555-1234 ok", "it is [number] ok"),
        ("try +1 555.123.4567", "try +[number]"),
        ("card 4111111111111111 thanks", "card [number] thanks"),
        ("mail jane.doe+x@example.co.uk now", "mail [email] now"),
        ("1 2 3 4 5 6 7 8", "[number]"),
    ],
)
def test_redacts_phone_like_runs_emails_and_long_digit_strings(said: str, kept: str) -> None:
    assert redact(said) == kept


@pytest.mark.parametrize("said", ["open at 9am for 30 days", "12 Example Street", "room 1234", "call 911"])
def test_ordinary_numbers_and_words_are_left_alone(said: str) -> None:
    assert redact(said) == said


async def test_turn_committed_text_is_redacted_when_transcripts_are_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    texts = {1: "my email is jane@example.com and number 555 123 4567"}
    with caplog.at_level(logging.INFO):
        rig = await make_rig(replies=["Ok."], texts=texts, settings=SessionSettings(log_transcripts=True))
        await rig.advance(1.2)
        rig.say(1, 800)
        await rig.advance(3.0)
    fields = [
        r.__dict__["fsva_fields"] for r in caplog.records if r.__dict__.get("fsva_event") == "turn_committed"
    ]
    assert fields[0]["text"] == "my email is [email] and number [number]"


async def test_no_text_is_logged_by_default(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        rig = await make_rig(replies=["Ok."], texts={1: "number 555 123 4567"})
        await rig.advance(1.2)
        rig.say(1, 800)
        await rig.advance(3.0)
    fields = [
        r.__dict__["fsva_fields"] for r in caplog.records if r.__dict__.get("fsva_event") == "turn_committed"
    ]
    assert fields and "text" not in fields[0]
