import operator
from typing import Annotated, Sequence

from langchain_core.messages import BaseMessage
from typing_extensions import TypedDict


class AgentState(TypedDict):
    # operator.add ensures messages are appended, not overwritten across graph turns
    messages: Annotated[Sequence[BaseMessage], operator.add]

    # Classified intent: "FAQ" | "BOOKING" | "EMERGENCY" | None
    intent: str | None

    # Patient context gathered during the conversation
    patient_id: str | None
    target_specialty: str | None
    booking_status: str | None

    # Accumulated TTS audio bytes for the current turn (list of per-sentence bytes)
    audio_chunks: list[bytes]
