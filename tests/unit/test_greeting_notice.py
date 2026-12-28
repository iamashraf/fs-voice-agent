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


def test_greeting_notice_is_one_short_sentence_before_the_question() -> None:
    assert support.greeting.index("Calls may be monitored or analyzed.") < support.greeting.index(
        "How can I help?"
    )
