"""
telegram.py
Owner notifications and approval prompts over a Telegram bot.

Delivery is best-effort: failures are logged and never raised, so a Telegram
outage can't break a live call.
"""

import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import Call, PendingBooking, get_owner_settings

logger = logging.getLogger(__name__)

API = "https://api.telegram.org"
CALENDAR_DOWN_EVERY = timedelta(hours=1)


def _post(method: str, payload: dict) -> bool:
    """Best-effort call: never raises. Returns True when Telegram accepted it."""
    if not settings.telegram_bot_token:
        logger.warning("Telegram not configured; dropping %s", method)
        return False
    try:
        resp = httpx.post(f"{API}/bot{settings.telegram_bot_token}/{method}", json=payload, timeout=10)
    except Exception as exc:
        logger.warning("Telegram %s failed: %s", method, type(exc).__name__)
        return False
    if not resp.is_success:
        logger.warning("Telegram %s returned %d", method, resp.status_code)
        return False
    return True


MAX_TEXT = 4000  # Telegram's limit is 4096 characters per message


def send_message(text: str, buttons: list[list[tuple[str, str]]] | None = None) -> bool:
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 1] + "…"
    payload: dict = {"chat_id": settings.telegram_owner_chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
        }
    return _post("sendMessage", payload)


def edit_message(chat_id: str, message_id: int, text: str) -> None:
    _post("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})


def answer_callback(callback_id: str, text: str = "") -> None:
    _post("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


def send_typing() -> None:
    _post("sendChatAction", {"chat_id": settings.telegram_owner_chat_id, "action": "typing"})


MAX_VOICE_BYTES = 10 * 1024 * 1024


def download_file(file_id: str) -> bytes:
    """Fetch a file the owner sent (a voice note). Raises on any failure."""
    base = f"{API}/bot{settings.telegram_bot_token}"
    meta = httpx.get(f"{base}/getFile", params={"file_id": file_id}, timeout=10)
    meta.raise_for_status()
    info = meta.json().get("result") or {}
    if int(info.get("file_size") or 0) > MAX_VOICE_BYTES:
        raise ValueError("file too large")
    path = info.get("file_path")
    if not path:
        raise ValueError("Telegram returned no file path")
    resp = httpx.get(f"{API}/file/bot{settings.telegram_bot_token}/{path}", timeout=20)
    resp.raise_for_status()
    return resp.content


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


# Used only when the database can't be read: keeps the hourly limit within this process.
_calendar_down_fallback: list[datetime] = []


def notify_calendar_down() -> None:
    """Alert the owner at most once an hour. The last alert time lives on owner_settings."""
    db = SessionLocal()
    try:
        row = get_owner_settings(db)
        now = datetime.now(UTC)
        last = row.calendar_down_alerted_at
        if (
            last is not None
            and (last if last.tzinfo else last.replace(tzinfo=UTC)) > now - CALENDAR_DOWN_EVERY
        ):
            return
        row.calendar_down_alerted_at = now
        db.commit()
    except Exception as exc:
        # Best-effort like every Telegram send: never break a live call. Fall back to an
        # in-process throttle so a database outage doesn't alert on every call.
        logger.warning("Calendar-down throttle failed: %s", type(exc).__name__)
        db.rollback()
        now = datetime.now(UTC)
        if _calendar_down_fallback and _calendar_down_fallback[0] > now - CALENDAR_DOWN_EVERY:
            return
        _calendar_down_fallback[:] = [now]
    finally:
        db.close()
    send_message("⚠️ I couldn't reach your Google Calendar during a call. Reconnect it from Settings.")
