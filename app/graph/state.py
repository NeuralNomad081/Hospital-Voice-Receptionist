"""
state.py
LangGraph state schema.

Only the fields actually consumed by the graph nodes live here. Anything that
was previously declared "for future use" has been removed — adding fields is
trivial when a real need surfaces; carrying dead fields forces every node
that returns a state update to think about whether to set them.
"""
from typing import Annotated

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


class AgentState(TypedDict):
    # `add_messages` supports both appending new messages and selective
    # removal via RemoveMessage(id=...) — required by the pruning node.
    messages: Annotated[list[BaseMessage], add_messages]

    # Authenticated patient identifier; used by tools that read/write
    # patient-scoped data (e.g. Google Calendar private extendedProperties).
    patient_id: str | None

    # Rolling plain-text summary of pruned (evicted) messages.
    # Prepended to the system prompt by chat_node on every turn so the LLM
    # retains context that has scrolled out of the active window.
    chat_summary: str
