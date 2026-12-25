"""Session scenarios over EarshotCall and the mod_earshot simulator."""

from __future__ import annotations

from fsva.replies.base import Message
from fsva.session.session import State
from fsva.testing import make_earshot_rig
from fsva.transport.base import EndReason

LONG = "Our hours are nine to five on weekdays. We also open on Saturday mornings."
TEXTS = {1: "what are your hours", 2: "do you open on sunday", 8: "uh huh"}


async def test_s1_over_earshot_answer_heard_in_full() -> None:
    rig = await make_earshot_rig(replies=["We open at nine."], texts=TEXTS)
    await rig.advance(1.5)
    assert rig.state() is State.LISTENING
    rig.say(1, 800)
    await rig.advance(4.0)
    assert rig.session.history[-1] == Message("assistant", "We open at nine.")
    heard = [f for f in rig.sim.frames if any(f)]
    assert len(heard) >= (1000 + 800) // 20  # greeting + answer frames reached the caller
    rig.sim.hangup()
    await rig.advance(0.5)
    assert rig.task.result() is EndReason.HANGUP


async def test_s9_socket_dropped_for_one_second_conversation_continues() -> None:
    rig = await make_earshot_rig(replies=[LONG, "No, we are closed on Sunday."], texts=TEXTS)
    await rig.advance(1.5)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(0.6)
    rig.sim.drop()
    await rig.advance(1.0)
    assert not rig.task.done()
    await rig.sim.connect()
    await rig.advance(6.0)
    assert rig.state() is State.LISTENING
    assert rig.session.history[-1] == Message("assistant", LONG)
    rig.say(2, 800)
    await rig.advance(4.0)
    assert rig.session.history[-2:] == [
        Message("user", "do you open on sunday"),
        Message("assistant", "No, we are closed on Sunday."),
    ]
    assert rig.sim.clears >= 1  # resume after reconnect cleared and replayed from the heard estimate
    rig.sim.hangup()
    await rig.advance(0.5)


async def test_backchannel_over_earshot_replays_sentence() -> None:
    rig = await make_earshot_rig(replies=[LONG], texts=TEXTS)
    await rig.advance(1.5)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(1.0)
    rig.say(8, 400)
    await rig.advance(7.0)
    assert rig.sim.clears == 1
    assert rig.session.history[-1] == Message("assistant", LONG)
    rig.sim.hangup()
    await rig.advance(0.5)
