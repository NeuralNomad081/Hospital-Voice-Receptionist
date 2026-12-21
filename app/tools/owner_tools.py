"""
owner_tools.py
Owner-only tools for the calls the assistant answered and the requests waiting on the owner.
"""

from datetime import UTC, datetime, timedelta

from langchain_core.tools import tool

from app.db.database import SessionLocal
from app.db.models import Call, Contact, PendingBooking
from app.services.booking import approve_pending, decline_pending
from app.services.calendar_service import CalendarUnavailable, get_owner_calendar
from app.tools.calendar_tools import NOT_CONNECTED, speak_time


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


MAX_CALLS = 20


@tool
def recent_calls(days: int = 2) -> str:
    """List calls the assistant answered in the last `days` days: who, when, outcome, message."""
    since = datetime.now(UTC) - timedelta(days=max(1, min(days, 30)))
    db = SessionLocal()
    try:
        query = db.query(Call).filter(Call.started_at >= since)
        total = query.count()
        calls = query.order_by(Call.started_at.desc()).limit(MAX_CALLS).all()
        if not calls:
            return "No calls in that time."
        names = {
            c.id: c.name for c in db.query(Contact).filter(Contact.id.in_([x.contact_id for x in calls]))
        }
        lines = []
        for c in calls:
            who = names.get(c.contact_id) or c.from_e164 or "withheld number"
            line = f"{speak_time(_aware(c.started_at))}: {who}, {c.outcome.replace('_', ' ')}"
            if c.summary:
                line += f". {c.summary}"
            if c.message:
                line += f" Message: {c.message}"
            if c.callback_requested:
                line += " (wants a call back)"
            lines.append(line)
        if total > len(calls):
            lines.append(
                f"(Showing the latest {len(calls)} of {total} calls. Ask about fewer days to see the rest.)"
            )
        return "\n".join(lines)
    finally:
        db.close()


@tool
def pending_requests() -> str:
    """List meeting requests from unknown callers that are waiting for the owner's approval."""
    db = SessionLocal()
    try:
        rows = (
            db.query(PendingBooking)
            .filter(PendingBooking.status == "pending")
            .order_by(PendingBooking.start_at)
            .all()
        )
        if not rows:
            return "Nothing is waiting for approval."
        return "\n".join(
            f"Request {p.id}: {p.caller_name}, {p.purpose}, {speak_time(_aware(p.start_at))}" for p in rows
        )
    finally:
        db.close()


DECIDED = {
    "approved": "Approved. The event is on the calendar{invite}.",
    "already_decided": "That request was already handled.",
    "expired": "That request has expired.",
    "slot_taken": "That time is no longer free, so it wasn't booked. Suggest another time to them.",
    "declined": "Declined.",
    "calendar_unavailable": NOT_CONNECTED,
}


@tool
def decide_request(request_id: int, approve: bool) -> str:
    """Approve or decline a pending meeting request by its number from pending_requests.
    Confirm with the owner before calling this."""
    db = SessionLocal()
    try:
        pb = db.get(PendingBooking, request_id)
        if pb is None:
            return "There's no request with that number."
        now = datetime.now(UTC)
        if not approve:
            return DECIDED[decline_pending(db, request_id, now)]
        try:
            result = approve_pending(db, get_owner_calendar(db), request_id, now)
        except CalendarUnavailable:
            result = "calendar_unavailable"
        invite = f" and an invite went to {pb.caller_email}" if pb.caller_email else ""
        return DECIDED[result].format(invite=invite)
    finally:
        db.close()


OWNER_TOOLS = [recent_calls, pending_requests, decide_request]
