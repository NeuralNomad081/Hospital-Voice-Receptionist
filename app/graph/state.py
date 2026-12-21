"""
state.py
LangGraph state schema.
"""

from typing import Annotated, Literal, NotRequired

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


class AgentState(TypedDict):
    # `add_messages` supports appending and RemoveMessage(id=...) — used by the pruning node.
    messages: Annotated[list[BaseMessage], add_messages]

    # Who is on the other end: drives the prompt and which tools are allowed.
    caller_role: Literal["owner", "known", "unknown"]
    caller_name: str | None
    call_id: int | None

    # Where the conversation happens: phone and web are spoken, telegram is text.
    channel: NotRequired[Literal["phone", "web", "telegram"]]

    # Rolling plain-text summary of pruned (evicted) messages.
    chat_summary: str
