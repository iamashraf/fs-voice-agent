"""Session: a failing TTS plus a refused transfer must end, and a crashed task ends the session."""

from __future__ import annotations

from fsva.clock import settle
from fsva.session.session import Session
from fsva.testing import make_rig
from fsva.transport.base import EndReason

Q = {1: "i want a person", 2: "x", 8: "uh huh", 9: ""}


async def test_tts_down_and_transfer_refused_hangs_up_instead_of_looping() -> None:
    rig = await make_rig(replies=["We open at nine."], texts=Q)
    await rig.advance(1.2)
    rig.tts.fail = True
    rig.control.refuse = True
    rig.say(1, 800)
    await rig.advance(10.0)
    assert rig.task.done()
    assert rig.control.hangups == 1
    assert len(rig.control.transfers) == 1
    assert rig.task.result() is EndReason.HANGUP


async def test_a_crashed_session_task_ends_the_session_with_error() -> None:
    rig = await make_rig(replies=["hi"], texts=Q)

    async def boom() -> None:
        raise RuntimeError("task blew up")

    Session._spawn(rig.session, boom())
    await settle()
    await rig.advance(0.1)
    assert rig.task.done()
    assert rig.task.result() is EndReason.ERROR


async def test_a_cancelled_session_task_does_not_end_the_session() -> None:
    rig = await make_rig(replies=["hi"], texts=Q)
    t = rig.session._spawn(rig.clock.sleep(100))
    await settle()
    t.cancel()
    await rig.advance(0.1)
    assert not rig.task.done()
    rig.audio.end(EndReason.HANGUP)
    await rig.advance(0.5)
