"""Login-help agent: a fixed-step LangGraph flow (ask username, check, confirm, reset).

Steps live in workflow state the session hands back each turn. The only mutating tool,
send_reset_link, runs only after the caller says yes, with a unique request id per turn.
"""

from __future__ import annotations

import re
from typing import Any, TypedDict

from langgraph.config import get_config, get_stream_writer
from langgraph.graph import END, START, StateGraph

from fsva.agents.definition import Agent, ToolContext, transfer_target
from fsva.providers.base import LanguageModel, TokenDelta
from fsva.replies.untrusted import UNTRUSTED_PREAMBLE, untrusted, wrap_callers

_LOCKED = {"jsmith", "alee"}  # demo data
SENT_RESETS: dict[str, str] = {}  # request_id -> username; a repeat request id sends nothing new
_YES = {"yes", "yeah", "yep", "sure", "ok", "okay", "please"}
_NO = {"no", "nope", "don't", "dont", "not"}


class LoginState(TypedDict, total=False):
    history: list[dict[str, str]]
    step: str
    username: str
    reset_request_id: str


def _last_user(state: LoginState) -> str:
    users = [m["content"] for m in state.get("history", []) if m["role"] == "user"]
    return users[-1] if users else ""


def _say(text: str) -> None:
    write = get_stream_writer()
    for word in text.split():
        write({"text": word + " "})


def _cfg() -> dict[str, Any]:
    return dict(get_config()["configurable"])


async def _extract_username(text: str, llm: LanguageModel) -> str | None:
    m = re.search(r"(?:user ?name|login|account)(?: is)?\s+([a-z0-9_.]{2,32})", text.lower())
    if m:
        return m.group(1)
    words: list[str] = re.findall(r"[a-z0-9_.]{2,32}", text.lower())
    if len(words) == 1:
        return words[0]
    # one LLM call at most before the reply starts
    msgs = [
        {
            "role": "system",
            "content": f"Reply with only the username in the text, or NONE. {UNTRUSTED_PREAMBLE}",
        },
        {"role": "user", "content": untrusted(text)},
    ]
    out = "".join([ev.text async for ev in llm.reply(msgs, []) if isinstance(ev, TokenDelta)]).strip().lower()
    return None if not out or out == "none" else re.sub(r"[^a-z0-9_.]", "", out)[:32] or None


async def account_status(ctx: ToolContext, username: str) -> str:
    """Check whether an account is locked."""
    return "locked" if username in _LOCKED else "active"


async def send_reset_link(ctx: ToolContext, username: str, request_id: str) -> str:
    """Mutating: email a reset link. Idempotent by request_id."""
    SENT_RESETS.setdefault(request_id, username)
    return "sent"


def _route(state: LoginState) -> str:
    if any(w in _last_user(state).lower() for w in ("person", "human", "agent")):
        return "handoff"
    return state.get("step", "ask_username")


async def ask_username(state: LoginState) -> LoginState:
    c = _cfg()
    name = await _extract_username(_last_user(state), c["llm"])
    if name is None:
        _say("Sorry, I did not catch that. What is your username?")
        return {"step": "ask_username"}
    ctx = ToolContext(c["call_id"], "login_help", {})
    if await account_status(ctx, name) == "locked":
        _say(f"The account {name} is locked. Shall I send a reset link to the email on file?")
        return {"step": "confirm_reset", "username": name}
    _say(f"The account {name} is active. Please try your password again.")
    return {"step": "done", "username": name}


async def confirm_reset(state: LoginState) -> LoginState:
    c = _cfg()
    words = set(re.findall(r"[a-z']+", _last_user(state).lower()))
    if words & _NO:
        _say("Okay, I will not send it. Is there anything else?")
        return {"step": "done"}
    if not words & _YES:
        _say("Please say yes or no. Shall I send the reset link?")
        return {"step": "confirm_reset"}
    request_id = f"{c['call_id']}-t{c['turn_id']}"
    await send_reset_link(ToolContext(c["call_id"], "login_help", {}), state["username"], request_id)
    get_stream_writer()(
        {"durable": {"step": "done", "username": state["username"], "reset_request_id": request_id}}
    )
    _say("Done. I sent a reset link to your email. Is there anything else?")
    return {"step": "done", "reset_request_id": request_id}


async def done(state: LoginState) -> LoginState:
    c = _cfg()
    msgs = [
        {
            "role": "system",
            "content": f"You help callers log in. One short spoken sentence. {UNTRUSTED_PREAMBLE}",
        },
        *wrap_callers(state.get("history", [])),
    ]
    write = get_stream_writer()
    async for ev in c["llm"].reply(msgs, []):  # tokens stream straight out
        if isinstance(ev, TokenDelta):
            write({"text": ev.text})
    return {"step": "done"}


async def handoff(state: LoginState) -> LoginState:
    agent: Agent = _cfg()["agent"]
    _say("Okay, connecting you to a person now.")
    get_stream_writer()({"action": "transfer", "destination": agent.destination("person")})
    return {"step": "done"}


def build_graph() -> Any:
    g = StateGraph(LoginState)
    for name, fn in (
        ("ask_username", ask_username),
        ("confirm_reset", confirm_reset),
        ("done", done),
        ("handoff", handoff),
    ):
        g.add_node(name, fn)
        g.add_edge(name, END)
    g.add_conditional_edges(START, _route, ["ask_username", "confirm_reset", "done", "handoff"])
    return g.compile()  # no checkpointer: the session owns history


agent = Agent(
    name="login_help",
    instructions="You help callers who cannot log in.",
    greeting="Hi, this is the automated assistant. Calls may be monitored or analyzed. What is your username?",
    transfer_to={"person": transfer_target()},
    engine=build_graph(),
)
