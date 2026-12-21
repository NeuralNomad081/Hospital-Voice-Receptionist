"""
telegram_routes.py
Webhook for the owner's Telegram bot:
  - Approve / Decline / Other time buttons on booking requests
  - text messages and voice notes: the owner chatting with their assistant

Security: requests must carry the secret set with setWebhook, and only the
owner's chat id is acted on.
"""

import asyncio
import hmac
import logging
from collections import deque
from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, Header, HTTPException

from app.config import settings
from app.db.database import get_db
from app.db.models import PendingBooking
from app.services import owner_chat, tasks, telegram
from app.services.audio_service import transcribe
from app.services.booking import approve_pending, decline_pending
from app.services.calendar_service import CalendarUnavailable, get_owner_calendar

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/telegram")

APPROVE_TEXT = {
    "approved": "✅ Approved — event created{invite}.",
    "already_decided": "Already handled.",
    "expired": "⌛ This request expired.",
    "slot_taken": "⚠️ That slot is no longer free. Call them back to pick another time.",
    "calendar_unavailable": "⚠️ Couldn't reach your calendar. Reconnect it from Settings, then try again.",
}


def _handle(db, action: str, pending_id: int) -> str:
    now = datetime.now(UTC)
    pb = db.get(PendingBooking, pending_id)
    if action == "approve":
        try:
            result = approve_pending(db, get_owner_calendar(db), pending_id, now)
        except CalendarUnavailable:
            result = "calendar_unavailable"
        invite = f" and invite sent to {pb.caller_email}" if pb is not None and pb.caller_email else ""
        return APPROVE_TEXT[result].format(invite=invite)
    result = decline_pending(db, pending_id, now)
    if result == "already_decided" or pb is None:
        return "Already handled."
    if action == "other":
        contact = ", ".join(x for x in (pb.caller_e164, pb.caller_email) if x) or "no contact details"
        return f"Declined. Reach {pb.caller_name} to suggest another time: {contact}"
    return "❌ Declined."


HELLO = (
    "Hi! I'm your assistant. Ask me what's on your calendar, who called, or to book, move or cancel "
    "something. You can send voice notes too."
)
_seen_updates: deque[int] = deque(maxlen=200)  # Telegram retries slow webhooks; answer each update once


def _owner_chat(chat_id: str) -> bool:
    return bool(settings.telegram_owner_chat_id) and chat_id == str(settings.telegram_owner_chat_id)


def _callback(db, cq: dict) -> None:
    message = cq.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    if not _owner_chat(chat_id):
        logger.warning("Ignoring Telegram update from a non-owner chat.")
        return
    parts = (cq.get("data") or "").split(":")
    actions = {"pb": {"approve", "decline", "other"}, "task": {"done", "snooze"}}
    if len(parts) != 3 or parts[2] not in actions.get(parts[0], ()) or not parts[1].isdigit():
        telegram.answer_callback(cq.get("id", ""), "Unknown action")
        return
    if parts[0] == "task":
        text = tasks.handle_button(db, int(parts[1]), parts[2], datetime.now(UTC))
    else:
        text = _handle(db, parts[2], int(parts[1]))
    telegram.answer_callback(cq.get("id", ""))
    original = message.get("text", "")
    telegram.edit_message(chat_id, message.get("message_id"), f"{original}\n\n{text}".strip())


async def _message_text(msg: dict) -> str:
    """The owner's words: typed text, or a transcribed voice note."""
    if msg.get("text"):
        return msg["text"].strip()
    voice = msg.get("voice") or msg.get("audio")
    if not voice:
        return ""
    try:
        audio = await asyncio.to_thread(telegram.download_file, voice["file_id"])
        return (await transcribe(audio, voice.get("mime_type") or "audio/ogg")).strip()
    except Exception as exc:
        logger.warning("Voice note failed: %s", type(exc).__name__)
        return ""


async def _owner_message(msg: dict) -> None:
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    if not _owner_chat(chat_id):
        logger.warning("Ignoring Telegram message from a non-owner chat.")
        return
    text = await _message_text(msg)
    if not text:
        if msg.get("voice") or msg.get("audio"):
            await asyncio.to_thread(telegram.send_message, "I couldn't make out that voice note. Try again?")
        return
    if text.split()[0] in {"/start", "/help"}:
        await asyncio.to_thread(telegram.send_message, HELLO)
        return
    await asyncio.to_thread(telegram.send_typing)
    answer = await owner_chat.reply(text, channel="telegram")
    await asyncio.to_thread(telegram.send_message, answer)


@router.post("/webhook")
async def webhook(
    update: dict = Body(default_factory=dict),
    x_telegram_bot_api_secret_token: str = Header(default=""),
    db=Depends(get_db),
):
    """Blocking DB, Google and Telegram calls run in worker threads so live audio streams keep flowing."""
    if not settings.telegram_webhook_secret or not hmac.compare_digest(
        x_telegram_bot_api_secret_token, settings.telegram_webhook_secret
    ):
        raise HTTPException(status_code=403, detail="Bad secret.")
    update_id = update.get("update_id")
    if isinstance(update_id, int):
        if update_id in _seen_updates:
            return {"ok": True}
        _seen_updates.append(update_id)
    try:
        if update.get("callback_query"):
            await asyncio.to_thread(_callback, db, update["callback_query"])
        elif update.get("message"):
            await _owner_message(update["message"])
    except Exception:
        # Forget the id so Telegram's retry of this failed update is handled, not skipped.
        if isinstance(update_id, int) and update_id in _seen_updates:
            _seen_updates.remove(update_id)
        raise
    return {"ok": True}
