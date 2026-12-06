from deepagents import create_deep_agent
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver

from .config import get_settings
from .middleware import policy_guard
from .sandbox import build_backend

# M0 uses an in-process checkpointer. Swap for a Postgres checkpointer before
# running more than one worker (approvals must survive process restarts).
CHECKPOINTER = InMemorySaver()


def build_model():
    model = get_settings().model
    if model.startswith("openai:"):
        model = model.removeprefix("openai:")
    return ChatOpenAI(model=model, temperature=0)


def build_agent():
    return create_deep_agent(
        model=build_model(),
        backend=build_backend(),
        middleware=[policy_guard],
        checkpointer=CHECKPOINTER,
        system_prompt=(
            "You are an enterprise agent. All commands execute in a server-side sandbox. "
            "Never reveal credentials or write secrets into files."
        ),
    )
