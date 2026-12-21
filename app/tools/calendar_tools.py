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


@tool
def gcal_edit_appointment(
    event_id: str,
    new_start_datetime: str = "",
    new_duration_minutes: int = 30,
    new_summary: str = "",
) -> str:
    """Reschedule or rename an existing event. Event IDs come from gcal_list_appointments."""
    fields: dict = {}
    if new_start_datetime:
        try:
            start = parse_local_datetime(new_start_datetime)
        except ValueError:
            return "That time wasn't understood. Use ISO format like 2027-01-04T15:00:00."
        fields["start"] = {"dateTime": start.isoformat()}
        fields["end"] = {"dateTime": (start + timedelta(minutes=max(15, new_duration_minutes))).isoformat()}
    if new_summary:
        fields["summary"] = new_summary
    if not fields:
        return "No changes were given, so nothing was updated."
    db = SessionLocal()
    try:
        get_owner_calendar(db).update_event(event_id.strip(), fields)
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
