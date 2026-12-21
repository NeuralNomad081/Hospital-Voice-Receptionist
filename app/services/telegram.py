"""
telegram.py
Owner notifications and approval prompts over a Telegram bot.

Delivery is best-effort: failures are logged and never raised, so a Telegram
outage can't break a live call.
"""

import logging
from zoneinfo import ZoneInfo

import httpx

from app.cache import get_redis_client
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import Call, PendingBooking

logger = logging.getLogger(__name__)

API = "https://api.telegram.org"
CALENDAR_DOWN_KEY = "telegram:calendar_down_sent"


def _post(method: str, payload: dict) -> None:
    if not settings.telegram_bot_token:
        logger.warning("Telegram not configured; dropping %s", method)
        return
    try:
        httpx.post(f"{API}/bot{settings.telegram_bot_token}/{method}", json=payload, timeout=10)
    except Exception as exc:
        logger.warning("Telegram %s failed: %s", method, type(exc).__name__)


def send_message(text: str, buttons: list[list[tuple[str, str]]] | None = None) -> None:
    payload: dict = {"chat_id": settings.telegram_owner_chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
        }
    _post("sendMessage", payload)


def edit_message(chat_id: str, message_id: int, text: str) -> None:
    _post("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})


def answer_callback(callback_id: str, text: str = "") -> None:
    _post("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


def _local(dt) -> str:
    from app.services.booking import _aware  # noqa: PLC0415 (avoid import cycle)

    return _aware(dt).astimezone(ZoneInfo(settings.owner_timezone)).strftime("%a %d %b, %I:%M %p")


def describe_pending(pb: PendingBooking) -> str:
    lines = [
        "📞 Booking request",
        f"From: {pb.caller_name} ({pb.caller_e164 or 'number withheld'})",
        f"Purpose: {pb.purpose}",
        f"When: {_local(pb.start_at)} – {_local(pb.end_at).split(', ')[-1]}",
    ]
    if pb.caller_email:
        lines.append(f"Email: {pb.caller_email}")
    return "\n".join(lines)


def notify_pending(pending_id: int) -> None:
    db = SessionLocal()
    try:
        pb = db.get(PendingBooking, pending_id)
        if pb is None:
            return
        send_message(
            describe_pending(pb),
            [
                [
                    ("Approve", f"pb:{pb.id}:approve"),
                    ("Decline", f"pb:{pb.id}:decline"),
                    ("Other time", f"pb:{pb.id}:other"),
                ]
            ],
        )
    finally:
        db.close()


def notify_call_summary(call_id: int) -> None:
    db = SessionLocal()
    try:
        call = db.get(Call, call_id)
        if call is None:
            return
        lines = [
            f"☎️ Call from {call.from_e164 or 'withheld number'} ({call.role})",
            f"Outcome: {call.outcome}",
            call.summary or "No summary.",
        ]
        if call.message:
            lines.append(f"Message: {call.message}")
        if call.callback_requested:
            lines.append("They asked for a call back.")
        send_message("\n".join(lines))
    finally:
        db.close()


def notify_calendar_down() -> None:
    """Alert the owner at most once an hour (best-effort dedupe via Redis)."""
    client = get_redis_client()
    if client is not None:
        try:
            if not client.set(CALENDAR_DOWN_KEY, "1", nx=True, ex=3600):
                return
        except Exception as exc:
            logger.warning("Redis dedupe failed: %s", type(exc).__name__)
    send_message("⚠️ I couldn't reach your Google Calendar during a call. Reconnect it from Settings.")
