"""Session scenarios from spec section 12, on a fake clock with fake audio and providers."""

import asyncio

from fsva.providers.base import LlmEvent, TokenDelta, ToolCallRequest
from fsva.replies.base import Message
from fsva.replies.untrusted import untrusted
from fsva.session.session import SessionSettings, State
from fsva.testing import make_rig
from fsva.transport.base import EndReason

GREETING = Message("assistant", "Hi, how can I help?")
Q_HOURS = {1: "what are your hours", 2: "can i book an appointment", 8: "uh huh", 9: ""}
LONG = "Our hours are nine to five on weekdays. We also open on Saturday mornings."


async def test_s1_caller_asks_agent_answers_heard_in_full() -> None:
    rig = await make_rig(replies=["We open at nine. We close at five."], texts={1: "when do you open"})
    await rig.advance(1.2)
    assert rig.state() is State.LISTENING
    assert rig.session.history == [GREETING]
    rig.say(1, 800)
    await rig.advance(1.5)
    assert rig.state() in (State.THINKING, State.SPEAKING)
    await rig.advance(3.0)
    assert rig.state() is State.LISTENING
    assert rig.session.history[1:] == [
        Message("user", "when do you open"),
        Message("assistant", "We open at nine. We close at five."),
    ]
    assert rig.audio.clears == 0
    assert [u for u in rig.audio.completed if u.startswith("u2-")] == ["u2-0-1", "u2-1-2"]


async def test_s2_pause_after_joining_word_stays_one_turn() -> None:
    rig = await make_rig(
        replies=["Done."], texts={3: "i need to update my address and", 4: "my phone number"}
    )
    await rig.advance(1.2)
    rig.say(3, 600)
    rig.silence(800)
    rig.say(4, 600)
    await rig.advance(4.0)
    users = [m for m in rig.session.history if m.role == "user"]
    assert users == [Message("user", "i need to update my address and my phone number")]
    assert len(rig.llm.calls) == 1


async def test_s3_interrupt_with_new_question_keeps_only_heard_text() -> None:
    rig = await make_rig(replies=[LONG, "Sure, I can book that."], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(1.0)
    rig.say(2, 1000)
    await rig.advance(2.5)
    assert rig.audio.clears == 1
    cleared_at = rig.audio.clear_times[0]
    (played,) = [p for p in rig.audio.clear_results[0] if p.utterance_id == "u2-0-1"]
    words = int(8 * played.position_ms / 1600)
    expected = " ".join(LONG.split()[:words]) + " [interrupted]"
    await rig.advance(4.0)
    assert rig.state() is State.LISTENING
    assert rig.session.history[1:] == [
        Message("user", "what are your hours"),
        Message("assistant", expected),
        Message("user", "can i book an appointment"),
        Message("assistant", "Sure, I can book that."),
    ]
    assert rig.llm.calls[1][-2] == {"role": "assistant", "content": expected}
    assert not [t for t, uid in rig.audio.frames if uid.startswith("u2-") and t > cleared_at]
    assert "u3-0-1" in rig.audio.completed


async def test_s4_backchannel_replays_interrupted_sentence_and_continues() -> None:
    rig = await make_rig(replies=[LONG], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(1.0)
    rig.say(8, 400)
    await rig.advance(6.0)
    assert rig.audio.clears == 1
    assert rig.state() is State.LISTENING
    assert rig.session.history[-1] == Message("assistant", LONG)
    assert len(rig.llm.calls) == 1
    replayed = [u for u in rig.audio.completed if u.startswith("u2-0-") and u != "u2-0-1"]
    assert len(replayed) == 1
    assert sum(1 for _, u in rig.audio.frames if u == replayed[0]) == 1600 // 20  # from the START
    assert any(u.startswith("u2-1-") for u in rig.audio.completed)


async def test_s5_short_cough_while_speaking_is_ignored() -> None:
    rig = await make_rig(replies=[LONG], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(1.0)
    rig.say(9, 150)
    await rig.advance(5.0)
    assert rig.audio.clears == 0
    assert rig.session.history[-1] == Message("assistant", LONG)


async def test_s5_long_cough_while_speaking_resumes_after_no_words() -> None:
    rig = await make_rig(replies=[LONG], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(1.0)
    rig.say(9, 400)
    await rig.advance(1.5)
    assert rig.state() is State.MAYBE_INTERRUPTED
    await rig.advance(6.0)
    assert rig.audio.clears == 1
    assert rig.session.history[-1] == Message("assistant", LONG)
    assert len(rig.llm.calls) == 1


async def test_s6_interrupt_before_first_audio_nothing_of_old_reply_heard() -> None:
    rig = await make_rig(
        replies=["Old answer.", "We open at ten on Saturday."],
        texts={1: "what are your hours", 2: "on saturday"},
        first_token_s=1.0,
    )
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.THINKING)
    await rig.advance(0.2)
    rig.say(2, 600)
    await rig.advance(5.0)
    assert len(rig.llm.calls) == 2
    assert rig.llm.calls[1][-1] == {"role": "user", "content": untrusted("what are your hours on saturday")}
    assert not [uid for _, uid in rig.audio.frames if uid.startswith("u2-")]
    assert rig.session.history[1:] == [
        Message("user", "what are your hours on saturday"),
        Message("assistant", "We open at ten on Saturday."),
    ]


async def test_s11_hangup_while_thinking_ends_everything() -> None:
    rig = await make_rig(replies=["Too late."], texts=Q_HOURS, first_token_s=2.0)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.THINKING)
    await rig.advance(0.5)
    rig.audio.hangup()
    await rig.advance(1.0)
    assert rig.task.done() and rig.task.result() is EndReason.HANGUP
    assert rig.llm.cancelled == 1
    left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert left == []


async def test_s13_cough_while_thinking_original_question_still_answered() -> None:
    rig = await make_rig(replies=["We open at nine."], texts=Q_HOURS, first_token_s=1.0)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.THINKING)
    await rig.advance(0.2)
    rig.say(9, 300)
    await rig.advance(4.0)
    assert len(rig.llm.calls) == 1
    assert rig.session.history[1:] == [
        Message("user", "what are your hours"),
        Message("assistant", "We open at nine."),
    ]
    assert "u2-0-1" in rig.audio.completed


async def test_keypad_interrupts_and_digits_go_to_model_as_one_message() -> None:
    rig = await make_rig(replies=[LONG, "Thanks."], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(0.6)
    for d in "12#":
        rig.audio.press(d)
        await rig.advance(0.3)
    await rig.advance(2.0)
    assert rig.audio.clears == 1
    assert rig.session.history[2].content.endswith("[interrupted]")
    assert rig.llm.calls[1][-1] == {"role": "user", "content": untrusted("[keypad] 12")}


TRANSFER: list[LlmEvent] = [
    TokenDelta("Let me connect you. "),
    ToolCallRequest("c1", "transfer_to_person", {"reason": "billing"}),
]


async def test_speak_then_act_transfers_after_line_fully_played() -> None:
    rig = await make_rig(replies=[TRANSFER], texts={1: "i want a person"})
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(4.0)
    assert rig.control.transfers == ["fsva_to_support"]
    assert rig.control.action_times[0] >= rig.audio.completed_times["u2-0-1"]
    await rig.advance(0.5)
    assert rig.task.result() is EndReason.TRANSFERRED
    assert not [
        t for t, _ in rig.audio.frames if t > rig.control.action_times[0]
    ]  # s10: no agent audio after


async def test_interrupting_the_line_cancels_the_action() -> None:
    rig = await make_rig(
        replies=[TRANSFER, "Sure, go ahead."], texts={1: "i want a person", 2: "can i book an appointment"}
    )
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(0.5)
    rig.say(2, 800)
    await rig.advance(5.0)
    assert rig.control.transfers == []
    assert rig.session.history[-1] == Message("assistant", "Sure, go ahead.")


async def test_no_answer_asks_twice_then_says_goodbye_and_hangs_up() -> None:
    rig = await make_rig()
    await rig.advance(40.0)
    lines = [m.content for m in rig.session.history if m.role == "assistant"]
    assert lines == [
        "Hi, how can I help?",
        "Are you still there?",
        "Are you still there?",
        "Thanks for calling. Goodbye.",
    ]
    assert rig.control.hangups == 1
    assert rig.task.result() is EndReason.HANGUP


async def test_max_agent_time_says_goodbye_and_ends() -> None:
    rig = await make_rig(settings=SessionSettings(max_agent_s=20, no_answer_s=100))
    await rig.advance(25.0)
    assert rig.session.history[-1] == Message("assistant", "Thanks for calling. Goodbye.")
    assert rig.control.hangups == 1


async def test_llm_fails_twice_apology_then_transfer_to_fallback() -> None:
    rig = await make_rig(replies=[RuntimeError("down"), RuntimeError("down")], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(6.0)
    assert len(rig.llm.calls) == 2
    assert rig.session.history[-1].content.startswith("Sorry")
    assert rig.control.transfers == ["fsva_to_fallback"]


async def test_tts_down_transfers_without_speaking() -> None:
    rig = await make_rig(replies=["We open at nine."], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.tts.fail = True
    rig.say(1, 800)
    await rig.advance(3.0)
    assert rig.control.transfers == ["fsva_to_fallback"]
    assert not [uid for _, uid in rig.audio.frames if uid.startswith("u2-")]


async def test_lost_connection_is_a_flag_conversation_continues() -> None:
    rig = await make_rig(replies=[LONG], texts=Q_HOURS)
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.until(lambda: rig.state() is State.SPEAKING)
    await rig.advance(0.5)
    rig.audio.drop_connection()
    await rig.advance(1.0)
    assert rig.state() is State.SPEAKING
    rig.audio.restore_connection()
    await rig.advance(5.0)
    assert rig.state() is State.LISTENING
    assert rig.session.history[-1] == Message("assistant", LONG)


async def test_lost_connection_longer_than_hold_ends_session() -> None:
    rig = await make_rig()
    await rig.advance(1.2)
    rig.audio.drop_connection()
    await rig.advance(9.5)
    assert rig.task.done() and rig.task.result() is EndReason.LOST


async def test_speech_inside_barge_guard_is_not_an_interruption() -> None:
    rig = await make_rig(texts=Q_HOURS)
    await rig.advance(0.1)
    rig.say(2, 300)
    await rig.advance(1.5)
    assert rig.audio.clears == 0
    assert rig.session.history == [GREETING]


async def test_speech_that_starts_in_guard_and_continues_is_rechecked_when_guard_ends() -> None:
    rig = await make_rig(texts=Q_HOURS)
    await rig.advance(0.2)
    rig.say(2, 1000)
    await rig.advance(0.45)
    assert rig.audio.clears == 1
    assert 0.5 <= rig.audio.clear_times[0] < 0.6


async def test_langgraph_agent_runs_fixed_steps_inside_a_session() -> None:
    import pytest

    pytest.importorskip("langgraph", reason="optional extra not installed: uv sync --extra langgraph")
    from fsva.agents import login_help

    login_help.SENT_RESETS.clear()
    rig = await make_rig(texts={1: "my username is jsmith", 2: "yes please"}, agent=login_help.agent)
    await rig.advance(3.0)
    rig.say(1, 900)
    await rig.advance(6.0)
    assert rig.session.engine_state["step"] == "confirm_reset"
    rig.say(2, 600)
    await rig.advance(6.0)
    assert login_help.SENT_RESETS == {"call-1-t3": "jsmith"}
    assert rig.session.history[-1].content.startswith("Done. I sent a reset link")


async def test_refused_transfer_says_goodbye_and_hangs_up() -> None:
    rig = await make_rig(replies=[TRANSFER], texts={1: "i want a person"})
    rig.control.refuse = True
    await rig.advance(1.2)
    rig.say(1, 800)
    await rig.advance(8.0)
    assert rig.control.transfers == ["fsva_to_support"]
    assert rig.session.history[-1] == Message("assistant", "Thanks for calling. Goodbye.")
    assert rig.control.hangups == 1
    assert rig.task.result() is EndReason.HANGUP
