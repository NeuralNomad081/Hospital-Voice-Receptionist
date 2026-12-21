"""
nodes.py
LangGraph nodes for the personal assistant.

  chat_node          : Gemini with the tools allowed for this caller's role
  guarded_tool_node  : runs tool calls, refusing any tool the caller's role doesn't allow
"""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_google_genai import ChatGoogleGenerativeAI

from app.config import settings
from app.graph.state import AgentState
from app.tools.assistant_tools import ALL_TOOLS, ROLE_TOOLS

logger = logging.getLogger(__name__)

NOT_PERMITTED = "Not permitted for this caller."

_llm = ChatGoogleGenerativeAI(
    model=settings.llm_model,
    google_api_key=settings.google_api_key,
    temperature=0.3,
    timeout=settings.llm_call_timeout_seconds,
    max_retries=2,
)
_llm_by_role = {role: _llm.bind_tools(tools) for role, tools in ROLE_TOOLS.items()}


def _owner_name() -> str:
    return settings.owner_first_name or "the owner"


def build_system_prompt(role: str, caller_name: str | None, now: datetime, channel: str = "phone") -> str:
    name = _owner_name()
    local = now.astimezone(ZoneInfo(settings.owner_timezone))
    where = "in a Telegram chat" if channel == "telegram" else "on the phone"
    lines = [
        f"You are {name}'s personal assistant, talking {where}. You are an AI assistant, "
        f"never {name} themself, and you never claim to be {name}.",
    ]
    if role == "owner":
        lines.append(
            f"You are talking with {name}. Help with anything they ask: their calendar, the calls you "
            "answered and requests waiting for approval, to-dos and reminders (sent on Telegram), "
            "their contacts and the notes they keep on people, and "
            "general questions, ideas or drafting text. "
            "Confirm before cancelling, moving or deciding anything."
        )
    else:
        lines.append(
            "Your job with callers: schedule calls, interviews and meetings in the calendar, or take a "
            f"message. Do not agree to anything else on {name}'s behalf."
        )
    lines.append(
        "Reply in the language you are spoken to — Hindi, English or Hinglish. Write Hindi words in "
        "Devanagari and English words in Latin script."
    )
    if channel == "telegram":
        lines.append("Keep replies short and plain: a few sentences or short lines. No markdown, no tables.")
    else:
        lines.append(
            "Keep every reply to one or two short spoken sentences. No markdown, no lists, no emoji."
        )
    lines.append(
        "Before booking for a caller, get their name, the purpose, and an email if they have one for the "
        f"invite. Use find_free_slots to offer times; pass times to tools as ISO 8601 in "
        f"{settings.owner_timezone}. Never invent free times."
    )
    if role == "unknown":
        lines.append(
            f"This caller is not on {name}'s approved list. Share only {name}'s first name — never a phone "
            f"number, email or address. Use request_booking: tell them {name} will approve the time, and they "
            "will be confirmed by calendar invite if they gave an email."
        )
    elif role == "known":
        lines.append(
            f"This caller is an approved contact of {name}. You may confirm bookings directly with book_event."
        )
    if caller_name:
        lines.append(f"The caller is saved as: {caller_name}.")
    lines.append(
        f"Current date and time: {local.strftime('%A, %d %B %Y, %I:%M %p')} ({settings.owner_timezone})."
    )
    return "\n".join(lines)


def chat_node(state: AgentState) -> dict:
    role = state.get("caller_role") or "unknown"
    prompt = build_system_prompt(
        role,
        state.get("caller_name"),
        datetime.now(ZoneInfo(settings.owner_timezone)),
        state.get("channel") or "phone",
    )
    if state.get("chat_summary"):
        prompt += f"\n\nEarlier in this conversation (summary):\n{state['chat_summary']}"
    messages = [SystemMessage(content=prompt)] + [
        m for m in state["messages"] if not isinstance(m, SystemMessage)
    ]
    response: AIMessage = _llm_by_role[role].invoke(messages)
    logger.info("chat_node: role=%s tool_calls=%s", role, bool(response.tool_calls))
    return {"messages": [response]}


async def guarded_tool_node(state: AgentState, config: RunnableConfig) -> dict:
    role = state.get("caller_role") or "unknown"
    allowed = {t.name for t in ROLE_TOOLS[role]}
    last = state["messages"][-1]
    out: list[ToolMessage] = []
    for call in getattr(last, "tool_calls", []) or []:
        if call["name"] not in allowed:
            logger.warning("Blocked tool %s for role %s", call["name"], role)
            out.append(ToolMessage(content=NOT_PERMITTED, tool_call_id=call["id"], name=call["name"]))
            continue
        try:
            result = await ALL_TOOLS[call["name"]].ainvoke({**call, "type": "tool_call"}, config)
        except Exception as exc:
            logger.error("Tool %s failed: %s", call["name"], type(exc).__name__)
            result = ToolMessage(
                content="That didn't work. Try again or take a message.",
                tool_call_id=call["id"],
                name=call["name"],
            )
        out.append(result)
    return {"messages": out}
