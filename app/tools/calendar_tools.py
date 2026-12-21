"""
calendar_tools.py
Owner-only LangChain tools over the owner's Google Calendar: list, edit, cancel.
(Booking for callers lives in assistant_tools.py and goes through the booking service.)
"""

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from langchain_core.tools import tool

from app.config import settings
from app.db.database import SessionLocal
from app.services.calendar_service import CalendarUnavailable, get_owner_calendar

logger = logging.getLogger(__name__)

NOT_CONNECTED = "I can't reach the calendar right now — it may need reconnecting from the Settings page."


def parse_local_datetime(dt_str: str) -> datetime:
    """Parse ISO 8601; a naive value is taken to be in the owner's timezone."""
    dt = datetime.fromisoformat(dt_str.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(settings.owner_timezone))
    return dt


def speak_time(dt: datetime) -> str:
    return dt.astimezone(ZoneInfo(settings.owner_timezone)).strftime("%A %d %B at %I:%M %p")


def _format_event(event: dict) -> str:
    start = parse_local_datetime(event["start"]["dateTime"])
    return f"{event.get('summary', 'Untitled')} — {speak_time(start)} (Event ID: {event.get('id')})"


@tool
def gcal_list_appointments(days_ahead: int = 7) -> str:
    """List the owner's upcoming calendar events for the next `days_ahead` days."""
    db = SessionLocal()
    try:
        events = get_owner_calendar(db).list_upcoming(days_ahead=days_ahead)
    except CalendarUnavailable:
        return NOT_CONNECTED
    finally:
        db.close()
    if not events:
        return f"Nothing on the calendar in the next {days_ahead} days."
    return "\n".join(_format_event(e) for e in events)


def _clashes(cal, event_id: str, start: datetime, end: datetime, current: tuple[datetime, datetime]) -> bool:
    """True if [start, end) overlaps a busy event other than the one being moved."""
    for b_start, b_end in cal.list_busy(start, end):
        if (b_start, b_end) == current:
            continue  # the event itself, at its old time
        if b_start < end and start < b_end:
            return True
    return False


@tool
def gcal_edit_appointment(
    event_id: str,
    new_start_datetime: str = "",
    new_duration_minutes: int = 0,
    new_summary: str = "",
) -> str:
    """Reschedule or rename an existing event. Event IDs come from gcal_list_appointments.
    Leave new_duration_minutes at 0 to keep the event's current length."""
    event_id = event_id.strip()
    fields: dict = {}
    if new_summary:
        fields["summary"] = new_summary
    if not new_start_datetime and not fields:
        return "No changes were given, so nothing was updated."
    db = SessionLocal()
    try:
        cal = get_owner_calendar(db)
        if new_start_datetime:
            try:
                start = parse_local_datetime(new_start_datetime)
            except ValueError:
                return "That time wasn't understood. Use ISO format like 2027-01-04T15:00:00."
            event = cal.get_event(event_id)
            old_start = parse_local_datetime(event["start"]["dateTime"])
            old_end = parse_local_datetime(event["end"]["dateTime"])
            length = (
                timedelta(minutes=new_duration_minutes) if new_duration_minutes > 0 else old_end - old_start
            )
            length = max(length, timedelta(minutes=15))
            end = start + length
            if _clashes(cal, event_id, start, end, (old_start, old_end)):
                return f"{speak_time(start)} clashes with another event, so nothing was moved. Pick another time."
            fields["start"] = {"dateTime": start.isoformat()}
            fields["end"] = {"dateTime": end.isoformat()}
        cal.update_event(event_id, fields)
    except CalendarUnavailable:
        return NOT_CONNECTED
    finally:
        db.close()
    return "Updated." + (f" New time: {speak_time(start)}." if new_start_datetime else "")


@tool
def gcal_cancel_appointment(event_id: str) -> str:
    """Cancel an event. Confirm with the owner before calling this."""
    db = SessionLocal()
    try:
        get_owner_calendar(db).delete_event(event_id.strip())
    except CalendarUnavailable:
        return NOT_CONNECTED
    finally:
        db.close()
    return "Cancelled."
