from fsva.turn.endpoint import RuleEndOfTurn, Signal, SpeechTracker, TurnSettings


def _feed(tr: SpeechTracker, prob: float, ms: int) -> list[Signal]:
    out: list[Signal] = []
    for _ in range(ms // 32):
        out += tr.window(prob)
    return out


def test_speech_needs_96ms_then_silence_thresholds_fire_once_in_order() -> None:
    tr = SpeechTracker(TurnSettings(), window_ms=32)
    assert _feed(tr, 1.0, 64) == []
    assert _feed(tr, 1.0, 64) == [Signal.SPEECH_START]
    assert _feed(tr, 0.0, 1600) == [Signal.TRANSCRIBE, Signal.COMMIT_CHECK, Signal.COMMIT_FORCE]


def test_speech_resume_inside_open_turn_restarts_silence_clock() -> None:
    tr = SpeechTracker(TurnSettings(), window_ms=32)
    _feed(tr, 1.0, 320)
    assert _feed(tr, 0.0, 800) == [Signal.TRANSCRIBE, Signal.COMMIT_CHECK]
    assert _feed(tr, 1.0, 128) == [Signal.SPEECH_RESUME]
    assert _feed(tr, 0.0, 320) == [Signal.TRANSCRIBE]


def test_short_blip_does_not_open_turn() -> None:
    tr = SpeechTracker(TurnSettings(), window_ms=32)
    assert _feed(tr, 1.0, 64) + _feed(tr, 0.0, 2000) == []


async def test_rule_end_of_turn_unfinished_words_and_no_full_stop_shortcut() -> None:
    eot = RuleEndOfTurn()
    assert await eot.judge(b"", "I want to change my address and") < 0.5
    assert await eot.judge(b"", "so um") < 0.5
    assert await eot.judge(b"", "I want the.") < 0.5  # Whisper adds a full stop: ignore it
    assert await eot.judge(b"", "I want to change my address") >= 0.5
