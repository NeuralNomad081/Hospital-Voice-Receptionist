"""
owner_chat.py
The owner talking to their assistant by text: one LangGraph thread per local day,
so each day starts fresh and the rolling summary keeps a long day short.
"""

import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, HumanMessage

from app.config import settings
from app.graph.builder import app_graph

logger = logging.getLogger(__name__)

FALLBACK = "Sorry, I couldn't do that just now. Please try again."


def _text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [c if isinstance(c, str) else c.get("text", "") for c in content if isinstance(c, str | dict)]
        return " ".join(p for p in parts if p).strip()
    return str(content).strip()


def thread_id(channel: str, now: datetime | None = None) -> str:
    local = (now or datetime.now(ZoneInfo(settings.owner_timezone))).astimezone(
        ZoneInfo(settings.owner_timezone)
    )
    return f"{channel}-owner-{local.date().isoformat()}"


async def reply(text: str, channel: str = "telegram") -> str:
    """Run one owner turn through the agent and return its reply text."""
    state = {
        "messages": [HumanMessage(content=text)],
        "caller_role": "owner",
        "caller_name": None,
        "call_id": None,
        "channel": channel,
    }
    config = {"configurable": {"thread_id": thread_id(channel), "call_id": None, "caller_e164": None}}
    try:
        final = await asyncio.wait_for(
            app_graph.ainvoke(state, config), timeout=settings.llm_turn_timeout_seconds
        )
    except Exception as exc:
        logger.error("Owner chat turn failed: %s", type(exc).__name__)
        return FALLBACK
    ai = [m for m in final.get("messages", []) if isinstance(m, AIMessage) and not m.tool_calls]
    return (_text(ai[-1].content) if ai else "") or FALLBACK
