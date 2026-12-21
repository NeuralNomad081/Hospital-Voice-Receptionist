"""
calls.py
Lifecycle of a phone call the assistant answers: start (classify caller), end (summarise, notify).
"""

import asyncio
import logging
from datetime import UTC, datetime

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI

from app.config import settings
from app.db.models import Call, Contact
from app.services.callers import CallerRole, classify_caller, normalize_phone
from app.services.telegram import notify_call_summary

logger = logging.getLogger(__name__)

_summary_llm = ChatGoogleGenerativeAI(
    model=settings.llm_model,
    google_api_key=settings.google_api_key,
    temperature=0.1,
    timeout=settings.llm_call_timeout_seconds,
)

_SUMMARY_PROMPT = (
    "Summarise this phone call for the person whose assistant answered it, in English, in at most three "
    "sentences: who called, why, and the outcome (booked, requested, message, or nothing). Plain text."
)


def start_call(db, provider_call_id: str, from_raw: str | None) -> tuple[Call, CallerRole, Contact | None]:
    role, contact = classify_caller(db, from_raw)
    call = db.query(Call).filter(Call.provider_call_id == provider_call_id).one_or_none()
    if call is None:
        call = Call(
            provider_call_id=provider_call_id,
            from_e164=normalize_phone(from_raw),
            role=role,
            contact_id=contact.id if contact else None,
        )
        db.add(call)
        db.commit()
    return call, role, contact


def _transcript(messages: list[BaseMessage]) -> str:
    lines = []
    for m in messages:
        if isinstance(m, HumanMessage):
            lines.append(f"Caller: {m.content}")
        elif isinstance(m, AIMessage) and isinstance(m.content, str) and m.content.strip():
            lines.append(f"Assistant: {m.content}")
    return "\n".join(lines)


async def summarize_transcript(messages: list[BaseMessage]) -> str:
    text = _transcript(messages)
    if not text:
        return "No conversation."
    try:
        resp = await _summary_llm.ainvoke([SystemMessage(_SUMMARY_PROMPT), HumanMessage(text)])
        return str(resp.content).strip() or "No summary."
    except Exception as exc:
        logger.warning("Call summary failed: %s", type(exc).__name__)
        return "Summary unavailable."


async def end_call(db, call_id: int, messages: list[BaseMessage]) -> Call:
    call = db.get(Call, call_id)
    call.ended_at = datetime.now(UTC)
    call.summary = await summarize_transcript(messages)
    await asyncio.to_thread(db.commit)
    # Telegram delivery is a blocking HTTP call: keep it off the loop that carries live call audio.
    await asyncio.to_thread(notify_call_summary, call_id)
    return call
