"""Every shipped agent says in its greeting that the caller speaks with an AI and that calls may be monitored."""

import pytest

from fsva.agents.definition import Agent
from fsva.agents.login_help import agent as login_help
from fsva.agents.support import agent as support


@pytest.mark.parametrize("agent", [support, login_help], ids=lambda a: a.name)
def test_greeting_says_ai_and_monitoring(agent: Agent) -> None:
    g = agent.greeting.lower()
    assert "automated assistant" in g
    assert "calls may be monitored or analyzed" in g


@pytest.mark.parametrize(
    ("agent", "question"), [(support, "How can I help?"), (login_help, "What is your username?")]
)
def test_greeting_notice_comes_before_the_question(agent: Agent, question: str) -> None:
    g = agent.greeting
    assert g.index("automated assistant") < g.index("Calls may be monitored or analyzed.") < g.index(question)
