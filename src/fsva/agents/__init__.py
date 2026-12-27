"""Agent registry: name -> loader. The dialplan sets fsva_agent to one of these names."""

from collections.abc import Callable

from fsva.agents.definition import Agent
from fsva.registry import Registry

AGENTS: Registry[Callable[[], Agent]] = Registry("agent")


def _support() -> Agent:
    from fsva.agents.support import agent

    return agent


def _login_help() -> Agent:
    from fsva.agents.login_help import agent  # needs the langgraph extra

    return agent


AGENTS.register("support", _support)
AGENTS.register("login_help", _login_help)


def load_agent(name: str) -> Agent:
    return AGENTS.get(name)()
