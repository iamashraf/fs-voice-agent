"""Both ReplyEngines pass the same contract, including cancel mid-reply (spec section 9)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from fsva.clock import FakeClock, settle
from fsva.providers.base import LlmEvent, TokenDelta, ToolCallRequest
from fsva.providers.fakes import FakeLlm, Script
from fsva.replies.base import (
    CallAction,
    Message,
    ReplyEngine,
    ReplyEvent,
    ReplyRequest,
    StateUpdate,
    TextDelta,
    ToolStarted,
)
from fsva.replies.plain import PlainReplyEngine

langgraph = pytest.importorskip("langgraph", reason="optional extra not installed: uv sync --extra langgraph")
from fsva.agents import login_help  # noqa: E402
from fsva.agents.support import agent as support  # noqa: E402
from fsva.replies.langgraph_engine import LangGraphReplyEngine  # noqa: E402

EngineMaker = Callable[[FakeClock, list[Script]], ReplyEngine]


def plain(clock: FakeClock, replies: list[Script]) -> ReplyEngine:
    return PlainReplyEngine(FakeLlm(clock, replies), support, clock=clock, call_id="c1")


def graph(clock: FakeClock, replies: list[Script]) -> ReplyEngine:
    return LangGraphReplyEngine(
        login_help.build_graph(), FakeLlm(clock, replies), login_help.agent, clock, "c1"
    )


ENGINES = {"plain": plain, "langgraph": graph}


async def _collect(engine: ReplyEngine, req: ReplyRequest, clock: FakeClock) -> list[ReplyEvent]:
    out: list[ReplyEvent] = []

    async def run() -> None:
        async for ev in engine.reply(req):
            out.append(ev)

    task = asyncio.create_task(run())
    for _ in range(50):
        if task.done():
            break
        await clock.advance(0.1)
    await task
    return out


@pytest.mark.parametrize("name", ENGINES)
async def test_streams_text_for_a_user_turn(name: str) -> None:
    clock = FakeClock()
    engine = ENGINES[name](clock, ["We can help with that today."])
    req = ReplyRequest(2, [Message("assistant", "Hi"), Message("user", "my username is jsmith")], {})
    events = await _collect(engine, req, clock)
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text.strip()
    assert sum(isinstance(e, TextDelta) for e in events) > 1  # streamed, not one blob


@pytest.mark.parametrize("name", ENGINES)
async def test_cancel_mid_reply_leaves_nothing_running(name: str) -> None:
    clock = FakeClock()
    engine = ENGINES[name](clock, ["one two three four five six seven eight nine ten"] * 3)
    req = ReplyRequest(2, [Message("user", "tell me a long story please")], {"step": "done"})
    seen: list[ReplyEvent] = []

    async def run() -> None:
        async for ev in engine.reply(req):
            seen.append(ev)

    task = asyncio.create_task(run())
    await clock.advance(0.35)
    assert seen
    task.cancel()
    await settle()
    assert task.cancelled()
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()] == []


@pytest.mark.parametrize("name", ENGINES)
async def test_call_action_is_returned_never_done_by_engine(name: str) -> None:
    clock = FakeClock()
    script: list[LlmEvent] = [
        TokenDelta("Connecting you now. "),
        ToolCallRequest("t1", "transfer_to_person", {"reason": "x"}),
    ]
    engine = ENGINES[name](clock, [script])
    req = ReplyRequest(2, [Message("user", "a person please")], {"step": "done"})
    events = await _collect(engine, req, clock)
    assert CallAction("transfer", "fsva_to_support") in events


async def test_login_flow_carries_state_and_confirms_before_mutating() -> None:
    clock = FakeClock()
    login_help.SENT_RESETS.clear()
    history = [Message("assistant", login_help.agent.greeting), Message("user", "my username is jsmith")]
    ev1 = await _collect(graph(clock, []), ReplyRequest(2, history, {}), clock)
    state1 = [e for e in ev1 if isinstance(e, StateUpdate)][-1].state
    assert state1["step"] == "confirm_reset" and login_help.SENT_RESETS == {}
    history += [Message("assistant", "locked, shall I send a link?"), Message("user", "yes please")]
    ev2 = await _collect(graph(clock, []), ReplyRequest(3, history, state1), clock)
    assert [e for e in ev2 if isinstance(e, StateUpdate) and e.durable]  # recorded even if the turn is cut
    assert login_help.SENT_RESETS == {"c1-t3": "jsmith"}
    assert login_help.build_graph().checkpointer is None


async def test_plain_engine_speaks_fallback_when_every_round_calls_tools() -> None:
    clock = FakeClock()
    call: list[LlmEvent] = [ToolCallRequest("t1", "nope", {})]
    engine = plain(clock, [call] * 4)
    req = ReplyRequest(2, [Message("user", "hello")], {})
    events = await _collect(engine, req, clock)
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text.strip()


async def test_transfer_with_no_spoken_text_says_the_fixed_line_and_skips_the_second_model_call() -> None:
    clock = FakeClock()
    call: list[LlmEvent] = [ToolCallRequest("t1", "transfer_to_person", {"reason": "asked"})]
    llm = FakeLlm(clock, [call])
    engine = PlainReplyEngine(llm, support, clock=clock, call_id="c1")
    req = ReplyRequest(2, [Message("user", "Can I speak to a person please?")], {})
    events = await _collect(engine, req, clock)
    spoken = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert spoken == support.transfer_line
    assert "?" not in spoken and len(spoken) < 60  # one short sentence, no question back to the caller
    assert CallAction("transfer", "fsva_to_support") in events
    assert len(llm.calls) == 1


async def test_plain_engine_drops_tool_call_with_unspoken_argument() -> None:
    clock = FakeClock()
    bad: list[LlmEvent] = [ToolCallRequest("t1", "account_status", {"username": "john"})]
    engine = plain(clock, [bad, "We are open nine to six."])
    req = ReplyRequest(2, [Message("user", "when do you open?")], {})
    events = await _collect(engine, req, clock)
    assert not any(isinstance(e, ToolStarted) for e in events)
    assert "nine to six" in "".join(e.text for e in events if isinstance(e, TextDelta))


async def test_plain_engine_runs_tool_when_argument_was_spoken() -> None:
    clock = FakeClock()
    good: list[LlmEvent] = [ToolCallRequest("t1", "account_status", {"username": "JSmith"})]
    engine = plain(clock, [good, "It is locked."])
    req = ReplyRequest(2, [Message("user", "my username is jsmith, is it locked?")], {})
    events = await _collect(engine, req, clock)
    assert [e.name for e in events if isinstance(e, ToolStarted)] == ["account_status"]


async def test_plain_engine_drops_tool_call_when_latest_user_text_does_not_match_when() -> None:
    clock = FakeClock()
    bad: list[LlmEvent] = [ToolCallRequest("t1", "end_call", {})]
    engine = plain(clock, [bad, "We are at 12 Example Street."])
    req = ReplyRequest(
        2,
        [Message("user", "goodbye"), Message("assistant", "Bye"), Message("user", "where is the store?")],
        {},
    )
    events = await _collect(engine, req, clock)  # "goodbye" earlier does not count: only the latest message
    assert not any(isinstance(e, ToolStarted) for e in events)
    assert "Example Street" in "".join(e.text for e in events if isinstance(e, TextDelta))


async def test_plain_engine_runs_tool_when_latest_user_text_matches_when() -> None:
    clock = FakeClock()
    call: list[LlmEvent] = [ToolCallRequest("t1", "end_call", {})]
    engine = plain(clock, [call, "Goodbye!"])
    req = ReplyRequest(2, [Message("user", "No thanks, that's all.")], {})
    events = await _collect(engine, req, clock)
    assert [e.name for e in events if isinstance(e, ToolStarted)] == ["end_call"]


async def test_tool_without_when_is_not_gated_by_latest_text() -> None:
    clock = FakeClock()
    call: list[LlmEvent] = [ToolCallRequest("t1", "account_status", {"username": "jsmith"})]
    engine = plain(clock, [call, "Locked."])
    req = ReplyRequest(
        3, [Message("user", "my username is jsmith"), Message("assistant", "ok"), Message("user", "so?")], {}
    )
    events = await _collect(engine, req, clock)
    assert [e.name for e in events if isinstance(e, ToolStarted)] == ["account_status"]
