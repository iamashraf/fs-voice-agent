"""A caller who talks over the abuse warning every time: does the second insult still reach the transfer?

The warning is a fixed line. When the caller cuts it off, the session stores only the words heard plus
"[interrupted]", and the engine looks for the full line in that stored text.
"""

from fsva.agents.support import agent as support
from fsva.session.session import State
from fsva.testing import make_rig

WARNING = support.abuse_warning_line or ""
INSULT = "you are an idiot"


async def test_the_second_insult_transfers_even_when_the_caller_talked_over_the_warning() -> None:
    rig = await make_rig(texts={1: INSULT, 2: INSULT, 3: INSULT}, agent=support)
    await rig.until(lambda: rig.state() is State.LISTENING)  # the greeting plays out first
    rig.say(1, 800)  # first insult: the engine answers with the fixed warning
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(0.6)  # the caller hears the first words only
    rig.say(2, 1000)  # and talks over it with the same insult
    await rig.advance(6.0)
    assistant = [m.content for m in rig.session.history if m.role == "assistant"]
    assert rig.control.transfers == ["fsva_to_support"], assistant


async def test_one_insult_whose_warning_was_cut_off_does_not_transfer_by_itself() -> None:
    rig = await make_rig(
        replies=["We open at nine."], texts={1: INSULT, 3: "what are your hours"}, agent=support
    )
    await rig.until(lambda: rig.state() is State.LISTENING)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(0.6)
    rig.say(3, 1000)  # talks over the warning with a polite question
    await rig.advance(6.0)
    assert rig.control.transfers == []
    assert "We open at nine." in [m.content for m in rig.session.history if m.role == "assistant"]
