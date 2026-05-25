"""
nodes.py
LangGraph node functions for the Voice Receptionist graph.

Nodes:
  - chat_node      : Calls Gemini with tool bindings; produces an AIMessage
  - tool_node      : Executes any tool_calls requested by the LLM
"""

import logging
from datetime import datetime

from langchain_core.messages import AIMessage, SystemMessage
from langgraph.prebuilt import ToolNode

from app.config import settings
from app.graph.state import AgentState
from app.tools.db_tools import book_appointment, check_availability
from app.tools.rag_tool import search_hospital_policy

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LLM setup — Gemini 2.5 Flash with tool bindings
# ---------------------------------------------------------------------------

from langchain_google_genai import ChatGoogleGenerativeAI

_tools = [search_hospital_policy, check_availability, book_appointment]

_llm = ChatGoogleGenerativeAI(
    model=settings.llm_model,
    google_api_key=settings.google_api_key,
    temperature=0.3,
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
    "  3. Booking appointments (use book_appointment)\n\n"
    "Always be concise, warm, and empathetic. If a patient mentions a medical emergency, "
    "immediately direct them to call 911 or go to the emergency room. "
    "Do not provide medical diagnoses or advice. "
    "When answering questions about dates or scheduling, always reason from the current date provided below."
)

# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

def _build_system_message() -> SystemMessage:
    """
    Build a SystemMessage with the current date/time stamped in.
    Called fresh on every turn so the LLM always has an accurate clock.
    """
    now = datetime.now()
    date_str = now.strftime("%A, %d %B %Y")   # e.g. "Saturday, 25 May 2025"
    time_str = now.strftime("%I:%M %p")        # e.g. "12:30 PM"
    content = (
        f"{SYSTEM_PROMPT}\n\n"
        f"Current date: {date_str}\n"
        f"Current time: {time_str}"
    )
    return SystemMessage(content=content)


def chat_node(state: AgentState) -> dict:
    """
    Primary reasoning node.
    Rebuilds the system prompt with the current date/time on every turn,
    then calls Gemini with tool bindings.
    Returns a dict with the new AIMessage to be appended to state["messages"].
    """
    # Strip any previous SystemMessage so we can inject a fresh-timestamped one
    messages = [m for m in state["messages"] if not isinstance(m, SystemMessage)]
    messages = [_build_system_message()] + messages

    logger.info("chat_node: invoking LLM with %d messages", len(messages))
    response: AIMessage = _llm_with_tools.invoke(messages)
    logger.info("chat_node: response tool_calls=%s", bool(response.tool_calls))

    return {"messages": [response]}
