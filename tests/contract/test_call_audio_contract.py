"""Contract every CallAudio must pass (spec section 4)."""

from __future__ import annotations

import numpy as np
from conftest import Harness

from fsva.transport.base import AudioIn, CallEnded, ConnectionLost, ConnectionRestored, Played


def tone(level: int, ms: int) -> bytes:
    return np.full(8 * ms, level, dtype="<i2").tobytes()


def played(h: Harness, uid: str) -> list[int]:
    return [e.position_ms for e in h.events if isinstance(e, Played) and e.utterance_id == uid]


async def test_play_keeps_order_and_does_not_block(harness: Harness) -> None:
    t0 = harness.clock.now()
    await harness.audio.play("a-1", tone(4000, 500))
    await harness.audio.finish("a-1")
    await harness.audio.play("b-1", tone(12000, 500))
    await harness.audio.finish("b-1")
    assert harness.clock.now() == t0  # play never waited on the clock
    await harness.clock.advance(1.5)
    levels = [lv for lv in harness.heard_levels() if lv]
    assert len(levels) == 50
    assert all(abs(lv - 4000) < 200 for lv in levels[:25]) and all(
        abs(lv - 12000) < 400 for lv in levels[25:]
    )


async def test_positions_increase_never_exceed_sent_and_final_is_full_length(harness: Harness) -> None:
    await harness.audio.play("u1-0-1", tone(4000, 1000))
    await harness.audio.finish("u1-0-1")
    await harness.clock.advance(2.0)
    pos = played(harness, "u1-0-1")
    assert pos == sorted(pos) and len(set(pos)) == len(pos)
    assert max(pos) <= 1000
    assert pos[-1] == 1000


async def test_short_remnant_is_padded_and_reported_full(harness: Harness) -> None:
    await harness.audio.play("u1-0-1", tone(4000, 1000)[:-100])  # not a whole frame
    await harness.audio.finish("u1-0-1")
    await harness.clock.advance(2.0)
    assert played(harness, "u1-0-1")[-1] >= 987


async def test_clear_returns_one_entry_per_unfinished_and_no_final_after(harness: Harness) -> None:
    await harness.audio.play("u1-0-1", tone(4000, 1000))
    await harness.audio.finish("u1-0-1")
    await harness.audio.play("u1-1-2", tone(4000, 1000))
    await harness.clock.advance(0.3)
    result = {p.utterance_id: p.position_ms for p in await harness.audio.clear()}
    assert set(result) == {"u1-0-1", "u1-1-2"}
    assert 100 <= result["u1-0-1"] <= 420
    assert result["u1-1-2"] == 0
    n = len(harness.events)
    await harness.clock.advance(1.5)
    after = [e for e in harness.events[n:] if isinstance(e, Played) and e.utterance_id.startswith("u1-")]
    assert after == []  # nothing for cleared utterances, in particular no final full-length report
    assert not [lv for lv in harness.heard_levels()[-50:] if lv]  # and nothing more was heard


async def test_audio_in_is_a_continuous_20ms_timeline(harness: Harness) -> None:
    harness.say(tone(4000, 400))
    await harness.clock.advance(1.0)
    frames = [e for e in harness.events if isinstance(e, AudioIn)]
    assert 48 <= len(frames) <= 51
    assert all(len(f.pcm) == 320 for f in frames)


async def test_lost_connection_estimates_and_never_waits(harness: Harness) -> None:
    await harness.audio.play("u1-0-1", tone(4000, 2000))
    await harness.audio.finish("u1-0-1")
    await harness.clock.advance(0.3)
    harness.drop()
    await harness.clock.advance(0.5)
    assert any(isinstance(e, ConnectionLost) for e in harness.events)
    t0 = harness.clock.now()
    result = await harness.audio.clear()  # returns at once, socket or not
    assert harness.clock.now() == t0
    assert [p.utterance_id for p in result] == ["u1-0-1"]
    assert 0 < result[0].position_ms <= 2000
    await harness.restore()
    await harness.clock.advance(1.0)
    assert any(isinstance(e, ConnectionRestored) for e in harness.events)
    frames = [e for e in harness.events if isinstance(e, AudioIn)]
    assert 88 <= len(frames) <= 92  # the gap was filled with silence


async def test_call_ended_is_last_and_exactly_once(harness: Harness) -> None:
    await harness.clock.advance(0.2)
    harness.hangup()
    await harness.clock.advance(0.2)
    await harness.audio.play("u9-0-1", tone(4000, 100))
    await harness.audio.clear()
    harness.hangup()
    await harness.clock.advance(0.5)
    ends = [i for i, e in enumerate(harness.events) if isinstance(e, CallEnded)]
    assert ends == [len(harness.events) - 1]
