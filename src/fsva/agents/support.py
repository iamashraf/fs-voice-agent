"""Example agent. Its name matches fsva_agent=support in the dialplan."""

from fsva.agents.definition import Agent, ToolContext

agent = Agent(
    name="support",
    instructions=(
        "You are a friendly phone support agent for Acme. Answer in one or two short spoken sentences. "
        "No lists, no markdown. If the caller asks for a person, call transfer_to_person. "
        "If the caller says goodbye, say goodbye and call end_call."
    ),
    greeting="Hi, how can I help?",
    voice="default",
    transfer_to={"person": "fsva_to_support"},
    engine="plain",
)

_LOCKED = {"jsmith", "alee"}  # demo data


@agent.tool(timeout_s=3)
async def account_status(ctx: ToolContext, username: str) -> str:
    """Check whether an account is locked."""
    return "locked" if username.lower() in _LOCKED else "active"
