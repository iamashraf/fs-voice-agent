"""EarshotCall behaviour that depends on mod_earshot's mark/clear rules (simulated)."""

from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest

from fsva.clock import FakeClock, settle
from fsva.transport.base import CallEnded, CallInfo, EndReason, Played
from fsva.transport.earshot import EarshotCall
from fsva.transport.earshot_sim import EarshotSim

_keep: set[asyncio.Task[None]] = set()


def tone(ms: int) -> bytes:
    return np.full(8 * ms, 4000, dtype="<i2").tobytes()


async def _setup() -> tuple[FakeClock, EarshotCall, EarshotSim, list[object]]:
    clock = FakeClock()
    call = EarshotCall(CallInfo("c", 8000, {}), clock)
    sim = EarshotSim(clock, call)
    await sim.connect()
    events: list[object] = []

    async def collect() -> None:
        async for ev in call.events():
            events.append(ev)

    _keep.add(asyncio.create_task(collect()))
    await settle()
    return clock, call, sim, events


async def test_send_ahead_never_more_than_one_second_in_freeswitch() -> None:
    clock, call, sim, _ = await _setup()
    await call.play("u1-0-1", tone(5000))
    await call.finish("u1-0-1")
    worst = 0
    for _ in range(300):
        await clock.advance(0.02)
        worst = max(worst, sim.buffered_ms())
    assert worst <= 1000
    assert sim.max_pending_marks <= 12
    await call.close()
    sim.stop()


async def test_first_mark_after_20ms_then_every_100ms() -> None:
    clock, call, sim, _ = await _setup()
    await call.play("u1-0-1", tone(500))
    await call.finish("u1-0-1")
    await clock.advance(1.0)
    names = [n for n in sim.marks_seen if n.startswith("u1-")]
    assert sim.mark_positions_ms[: len(names)] == [20, 120, 220, 320, 420, 500]
    await call.close()
    sim.stop()


async def test_mark_echoes_after_clear_are_ignored_until_fence() -> None:
    clock, call, sim, events = await _setup()
    await call.play("u1-0-1", tone(1000))
    await clock.advance(0.3)
    await call.clear()
    n = len(events)
    await clock.advance(0.1)
    assert sim.marks_echoed_after_clear > 0  # module echoes discarded marks right away (fact 2)
    assert not [e for e in events[n:] if isinstance(e, Played)]
    await call.close()
    sim.stop()


async def test_lost_fence_stops_blocking_after_500ms() -> None:
    clock, call, sim, events = await _setup()
    await call.play("u1-0-1", tone(1000))
    await clock.advance(0.3)
    sim.lose_fence = True
    await call.clear()
    await call.play("u2-0-1", tone(2000))
    await call.finish("u2-0-1")
    await clock.advance(3.0)
    pos = [e.position_ms for e in events if isinstance(e, Played) and e.utterance_id == "u2-0-1"]
    assert pos and pos[-1] == 2000 and min(pos) >= 500
    await call.close()
    sim.stop()


async def test_reconnect_sends_new_clear_and_fence_if_clear_was_pending() -> None:
    clock, call, sim, _ = await _setup()
    await call.play("u1-0-1", tone(2000))
    await clock.advance(0.3)
    sim.drop()
    await clock.advance(0.2)
    await call.clear()
    await sim.connect()
    await clock.advance(0.1)
    assert sim.clears == 1  # sent on the new socket
    await call.close()
    sim.stop()


async def test_every_reconnect_start_clears_again_even_with_no_clear_pending() -> None:
    clock, call, sim, _ = await _setup()
    await call.play("u1-0-1", tone(2000))
    await clock.advance(0.3)
    sim.drop()
    await clock.advance(0.2)
    await sim.connect()
    await clock.advance(0.1)
    assert sim.clears == 1  # FreeSWITCH may still hold audio from before the loss
    sim.drop()
    await clock.advance(0.2)
    await sim.connect()
    await clock.advance(0.1)
    assert sim.clears == 2
    await call.close()
    sim.stop()


async def test_estimate_after_socket_loss_is_not_capped_by_marks_that_can_no_longer_echo() -> None:
    clock, call, sim, _ = await _setup()
    await call.play("u1-0-1", tone(2000))
    await clock.advance(0.3)
    sim.drop()
    await clock.advance(5.0)  # FreeSWITCH played out everything it held
    (result,) = await call.clear()
    assert 1000 <= result.position_ms <= 2000
    await call.close()
    sim.stop()


async def test_clear_removes_played_events_already_queued_for_cleared_utterances() -> None:
    clock = FakeClock()
    call = EarshotCall(CallInfo("c", 8000, {}), clock)
    sim = EarshotSim(clock, call)
    await sim.connect()
    await call.play("u1-0-1", tone(300))
    await call.finish("u1-0-1")
    await call.play("u2-0-1", tone(2000))
    await clock.advance(0.5)  # u1 is fully played; nobody has read its Played events yet
    cleared = {p.utterance_id for p in await call.clear()}
    assert cleared == {"u2-0-1"}
    await call.close()
    sim.stop()
    seen = [e async for e in call.events()]
    assert [e for e in seen if isinstance(e, Played) and e.utterance_id == "u2-0-1"] == []
    assert [e for e in seen if isinstance(e, Played) and e.utterance_id == "u1-0-1"]  # kept: it was heard


async def test_transfer_success_on_result_or_stop_and_bounded_wait() -> None:
    clock, call, sim, events = await _setup()
    await call.transfer("fsva_to_support")
    await clock.advance(0.1)
    assert json.loads(sim.commands[0])["to"] == "fsva_to_support"
    assert [e for e in events if isinstance(e, CallEnded)] == [CallEnded(EndReason.TRANSFERRED)]
    await call.close()
    sim.stop()


async def test_transfer_with_no_answer_raises_after_2s_but_hangup_does_not() -> None:
    clock, call, sim, _ = await _setup()
    sim.respond_commands = False
    task = asyncio.create_task(call.transfer("fsva_to_support"))
    await clock.advance(1.9)
    assert not task.done()
    await clock.advance(0.2)
    with pytest.raises(RuntimeError, match="transfer refused"):
        task.result()
    hang = asyncio.create_task(call.hangup())
    await clock.advance(2.1)
    assert hang.result() is None
    await call.close()
    sim.stop()


async def test_transfer_without_a_socket_raises_and_hangup_does_not() -> None:
    call = EarshotCall(CallInfo("c", 8000, {}), FakeClock())
    with pytest.raises(RuntimeError, match="transfer refused"):
        await call.transfer("fsva_to_support")
    await call.hangup()


async def test_refused_transfer_raises_and_the_call_goes_on() -> None:
    clock, call, sim, events = await _setup()
    sim.command_ok = False
    task = asyncio.create_task(call.transfer("fsva_to_support"))
    await clock.advance(0.1)
    assert task.done()
    with pytest.raises(RuntimeError, match="transfer refused"):
        task.result()
    assert not [e for e in events if isinstance(e, CallEnded)]
    await call.close()
    sim.stop()


async def test_close_without_stop_is_lost_connection_not_end() -> None:
    clock, _, sim, events = await _setup()
    sim.drop()
    await clock.advance(0.1)
    assert not [e for e in events if isinstance(e, CallEnded)]
    sim.hangup_with_stop = True
    await sim.connect()
    sim.hangup()
    await clock.advance(0.1)
    assert [e for e in events if isinstance(e, CallEnded)] == [CallEnded(EndReason.HANGUP)]
    sim.stop()
