"""Example agent. Its name matches fsva_agent=support in the dialplan."""

from fsva.agents.definition import Agent, ToolContext

agent = Agent(
    name="support",
    instructions=(
        "You are a friendly phone support agent for Acme. Answer in one or two short spoken sentences. No lists, no markdown.\n"
        "Most questions need no tool. Answer them yourself in words, using only the FACTS.\n"
        "\n"
        "FACTS\n"
        "Hours: Monday to Saturday 9am to 6pm, closed on Sunday.\n"
        "Location: 12 Example Street, Springfield.\n"
        "Returns: within 30 days with a receipt.\n"
        "Shipping: within the United States only.\n"
        "Anything not listed here: say you do not know and offer to transfer to a person.\n"
        "\n"
        "RULES\n"
        "- account_status: only when the caller has said their username. Never guess a username.\n"
        "- transfer_to_person: only when the caller asks for a person or human.\n"
        "- end_call: only when the caller says goodbye or that they are done.\n"
        "- Hours, location, shipping, returns: never use a tool."
    ),
    greeting="Hi, how can I help?",
    voice="default",
    transfer_to={"person": "fsva_to_support"},
    engine="plain",
    when={
        "transfer_to_person": r"person|human|agent|representative|someone|operator|speak to|talk to",
        "end_call": r"bye|goodbye|that.?s all|that is all|no thanks|i.?m done|i am done|nothing else|hang up",
    },
)

_LOCKED = {"jsmith", "alee"}  # demo data


@agent.tool(timeout_s=3, spoken=("username",))
async def account_status(ctx: ToolContext, username: str) -> str:
    """Look up an account. Only when the caller has said their username out loud."""
    return "locked" if username.lower() in _LOCKED else "active"
