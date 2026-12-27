"""The worker wraps its STT and TTS in deadlines; the limits come from the environment."""

from __future__ import annotations

import pytest

from fsva.clock import FakeClock
from fsva.providers.deadline import DeadlineStt, DeadlineTts
from fsva.worker.factory import fake_providers, with_deadlines


def test_stt_and_tts_come_back_wrapped_with_the_default_limits() -> None:
    p = with_deadlines(fake_providers(FakeClock()), FakeClock(), {})
    stt, tts = p.stt(), p.tts()
    assert isinstance(stt, DeadlineStt) and isinstance(tts, DeadlineTts)
    assert stt.seconds == 8.0 and tts.seconds == 8.0


def test_limits_are_read_from_the_environment() -> None:
    p = with_deadlines(
        fake_providers(FakeClock()),
        FakeClock(),
        {"FSVA_STT_TIMEOUT_S": "3", "FSVA_TTS_TIMEOUT_S": "12.5"},
    )
    stt, tts = p.stt(), p.tts()
    assert isinstance(stt, DeadlineStt) and isinstance(tts, DeadlineTts)
    assert stt.seconds == 3.0 and tts.seconds == 12.5


@pytest.mark.parametrize("bad", ["0", "-1", "soon", "", "nan", "inf"])
def test_a_bad_limit_fails_at_startup_naming_the_variable(bad: str) -> None:
    with pytest.raises(SystemExit, match="FSVA_STT_TIMEOUT_S"):
        with_deadlines(fake_providers(FakeClock()), FakeClock(), {"FSVA_STT_TIMEOUT_S": bad})


def test_llm_and_vad_are_left_alone() -> None:
    base = fake_providers(FakeClock())
    p = with_deadlines(base, FakeClock(), {})
    assert p.llm is base.llm and p.vad is base.vad
