"""Agent registry: name -> definition. The dialplan sets fsva_agent to one of these names."""

from fsva.agents.definition import Agent


def load_agent(name: str) -> Agent:
    if name == "support":
        from fsva.agents.support import agent

        return agent
    if name == "login_help":
        from fsva.agents.login_help import agent as login_agent  # needs the langgraph extra

        return login_agent
    raise KeyError(f"unknown agent {name!r}")
