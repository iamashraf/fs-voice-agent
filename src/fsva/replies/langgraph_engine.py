"""LangGraphReplyEngine: fixed-step flows behind the ReplyEngine contract (optional extra).

Rules (spec section 9): the session owns history and passes it every turn (no checkpointer);
the graph runs one turn then ends; workflow state leaves as StateUpdate and comes back in
the next request; text is streamed; call actions are returned, never carried out here.
Graph nodes talk to the engine through LangGraph's stream writer:
{"text": ...}, {"action": "transfer"|"hangup", "destination": ...}, {"durable": {...}}.
This is the only module (with agents that build graphs) allowed to import langgraph.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fsva.agents.definition import Agent
from fsva.clock import Clock
from fsva.providers.base import LanguageModel
from fsva.replies.base import CallAction, ReplyEvent, ReplyRequest, StateUpdate, TextDelta


class LangGraphReplyEngine:
    def __init__(self, graph: Any, llm: LanguageModel, agent: Agent, clock: Clock, call_id: str):
        if getattr(graph, "checkpointer", None):
            raise ValueError("the session owns history: compile the graph without a checkpointer")
        self._graph = graph
        self._llm = llm
        self._agent = agent
        self._clock = clock
        self._call_id = call_id

    async def reply(self, request: ReplyRequest) -> AsyncIterator[ReplyEvent]:
        state_in = {
            **dict(request.state),
            "history": [{"role": m.role, "content": m.content} for m in request.history],
        }
        config = {
            "configurable": {
                "llm": self._llm,
                "agent": self._agent,
                "clock": self._clock,
                "call_id": self._call_id,
                "turn_id": request.turn_id,
            }
        }
        final: dict[str, Any] = {}
        async for mode, chunk in self._graph.astream(
            state_in, config=config, stream_mode=["custom", "values"]
        ):
            if mode == "values":
                final = dict(chunk)
            elif "text" in chunk:
                yield TextDelta(str(chunk["text"]))
            elif "action" in chunk:
                yield CallAction(chunk["action"], chunk.get("destination"))
            elif "durable" in chunk:
                yield StateUpdate(dict(chunk["durable"]), durable=True)
        final.pop("history", None)
        yield StateUpdate(final)
