"""
nodes.py
LangGraph node functions for the Voice Receptionist graph.

Nodes:
  - chat_node      : Calls Gemini with tool bindings; produces an AIMessage
  - tool_node      : Executes any tool_calls requested by the LLM
"""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, SystemMessage
from langgraph.prebuilt import ToolNode

from app.config import settings
from app.graph.state import AgentState
from app.tools.db_tools import book_appointment, check_availability
from app.tools.rag_tool import search_hospital_policy
from app.tools.calendar_tools import (
    gcal_list_appointments,
    gcal_book_appointment,
    gcal_edit_appointment,
    gcal_cancel_appointment,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LLM setup — Gemini 2.5 Flash with tool bindings
# ---------------------------------------------------------------------------

from langchain_google_genai import ChatGoogleGenerativeAI

_tools = [
    # Hospital knowledge base
    search_hospital_policy,
    # Appointment slot database (availability + booking records)
    check_availability,
    book_appointment,
    # Google Calendar sync (read, write, edit, cancel)
    gcal_list_appointments,
    gcal_book_appointment,
    gcal_edit_appointment,
    gcal_cancel_appointment,
]

_llm = ChatGoogleGenerativeAI(
    model=settings.llm_model,
    google_api_key=settings.google_api_key,
    temperature=0.3,
    timeout=settings.llm_call_timeout_seconds,
    max_retries=2,
)
_llm_with_tools = _llm.bind_tools(_tools)

# ---------------------------------------------------------------------------
# Standard LangChain ToolNode (handles tool_calls → ToolMessages automatically)
# ---------------------------------------------------------------------------

tool_node = ToolNode(_tools)

# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are a friendly and professional AI receptionist for City General Hospital. "
    "Your role is to help patients with:\n"
    "  1. Hospital policies and department hours (use search_hospital_policy)\n"
    "  2. Checking appointment availability (use check_availability)\n"
    "  3. Booking appointments (use book_appointment, then ALWAYS follow up with gcal_book_appointment to sync to Google Calendar)\n"
    "  4. Viewing upcoming appointments (use gcal_list_appointments)\n"
    "  5. Rescheduling an existing appointment (use gcal_edit_appointment with the Event ID from gcal_list_appointments)\n"
    "  6. Cancelling an appointment (confirm with the patient first, then use gcal_cancel_appointment)\n\n"
    "IMPORTANT WORKFLOW FOR NEW BOOKINGS:\n"
    "  Step 1 – Use check_availability to find an open slot. Each slot is reserved for ~90 seconds.\n"
    "  Step 2 – Confirm the slot and patient name with the patient quickly.\n"
    "  Step 3 – Call book_appointment(slot_id, patient_name). The result includes 'Doctor ID: N'.\n"
    "  Step 4 – Immediately call gcal_book_appointment, passing doctor_id=N from step 3.\n"
    "  Step 5 – Share the Google Calendar Event ID with the patient for future reference.\n\n"
    "Always be concise, warm, and empathetic. If a patient mentions a medical emergency, "
    "immediately direct them to call 911 or go to the emergency room. "
    "Do not provide medical diagnoses or advice. "
    "When answering questions about dates or scheduling, always reason from the current date provided below."
)

# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

def _build_system_message(chat_summary: str = "") -> SystemMessage:
    """
    Build a SystemMessage with the current date/time stamped in.
    Called fresh on every turn so the LLM always has an accurate clock.
    If a chat_summary is provided, it is appended to the prompt.
    """
    tz = ZoneInfo(settings.hospital_timezone)
    now = datetime.now(tz)
    date_str = now.strftime("%A, %d %B %Y")   # e.g. "Saturday, 25 May 2025"
    time_str = now.strftime("%I:%M %p %Z")
    
    content = (
        f"{SYSTEM_PROMPT}\n\n"
        f"Current date: {date_str}\n"
        f"Current time: {time_str}"
    )

    if chat_summary:
        content += (
            "\n\n**Previous conversation summary** (earlier messages have been "
            "condensed to save context):\n\n"
            f"{chat_summary}\n\n"
            "---\nContinue the conversation naturally based on the above context."
        )

    return SystemMessage(content=content)


def chat_node(state: AgentState) -> dict:
    """
    Primary reasoning node.
    Rebuilds the system prompt with the current date/time on every turn,
    then calls Gemini with tool bindings.

    If earlier messages were pruned by prune_messages_node, the rolling
    chat_summary is appended to the SystemMessage so the LLM retains awareness
    of earlier conversation turns (e.g. appointments already booked).

    Returns a dict with the new AIMessage to be appended to state["messages"].
    """
    # Strip any previous SystemMessage so we can inject a fresh-timestamped one
    messages = [m for m in state["messages"] if not isinstance(m, SystemMessage)]

    # Pass the rolling summary (if any) into the single SystemMessage
    chat_summary = state.get("chat_summary", "")
    messages = [_build_system_message(chat_summary)] + messages

    logger.info("chat_node: invoking LLM with %d messages", len(messages))
    response: AIMessage = _llm_with_tools.invoke(messages)
    logger.info("chat_node: response tool_calls=%s", bool(response.tool_calls))

    return {"messages": [response]}
