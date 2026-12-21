"""
telegram_routes.py
Webhook for the owner's Telegram bot: Approve / Decline / Other time buttons.

Security: requests must carry the secret set with setWebhook, and only the
owner's chat id is acted on.
"""

import hmac
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, Header, HTTPException

from app.config import settings
from app.db.database import get_db
from app.db.models import PendingBooking
from app.services import telegram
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


@router.post("/webhook")
def webhook(
    update: dict = Body(default_factory=dict),
    x_telegram_bot_api_secret_token: str = Header(default=""),
    db=Depends(get_db),
):
    """Plain `def`: FastAPI runs it in the threadpool, so the sync DB, Google and Telegram
    calls below never block the event loop serving live /api/converse streams."""
    if not settings.telegram_webhook_secret or not hmac.compare_digest(
        x_telegram_bot_api_secret_token, settings.telegram_webhook_secret
    ):
        raise HTTPException(status_code=403, detail="Bad secret.")
    cq = update.get("callback_query")
    if not cq:
        return {"ok": True}
    message = cq.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    if chat_id != str(settings.telegram_owner_chat_id):
        logger.warning("Ignoring Telegram update from a non-owner chat.")
        return {"ok": True}
    parts = (cq.get("data") or "").split(":")
    if (
        len(parts) != 3
        or parts[0] != "pb"
        or not parts[1].isdigit()
        or parts[2] not in {"approve", "decline", "other"}
    ):
        telegram.answer_callback(cq.get("id", ""), "Unknown action")
        return {"ok": True}
    text = _handle(db, parts[2], int(parts[1]))
    telegram.answer_callback(cq.get("id", ""))
    original = message.get("text", "")
    telegram.edit_message(chat_id, message.get("message_id"), f"{original}\n\n{text}".strip())
    return {"ok": True}
