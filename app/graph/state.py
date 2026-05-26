from typing import Annotated

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


class AgentState(TypedDict):
    # add_messages supports both appending new messages and selective
    # removal via RemoveMessage(id=...) — required for the pruning node.
    messages: Annotated[list[BaseMessage], add_messages]

    # Classified intent: "FAQ" | "BOOKING" | "EMERGENCY" | None
    intent: str | None

    # Patient context gathered during the conversation
    patient_id: str | None
    target_specialty: str | None
    booking_status: str | None

    # Accumulated TTS audio bytes for the current turn (list of per-sentence bytes)
    audio_chunks: list[bytes]

    # Rolling plain-text summary of pruned (evicted) messages.
    # Injected by chat_node as a context hint so the LLM retains earlier context.
    chat_summary: str
