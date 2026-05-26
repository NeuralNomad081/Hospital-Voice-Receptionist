"""
calendar_tools.py
LangChain @tools for Google Calendar integration.

Tools available to the LLM
---------------------------
  gcal_list_appointments   – List upcoming appointments from Google Calendar
  gcal_book_appointment    – Create a new Google Calendar event for a confirmed booking
  gcal_edit_appointment    – Reschedule or update an existing calendar event
  gcal_cancel_appointment  – Cancel/delete a calendar event

These tools are called AFTER the DB tools (check_availability / book_appointment)
confirm a slot. The LLM is instructed to sync every booking to Google Calendar.
"""

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional

from langchain_core.tools import tool
from langchain_core.runnables import RunnableConfig

from app.config import settings
from app.services.calendar_service import (
    create_event,
    delete_event,
    list_upcoming_events,
    update_event,
)

logger = logging.getLogger(__name__)

# Default appointment duration in minutes (used when only a start time is given)
DEFAULT_DURATION_MINUTES = 30


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _parse_datetime(dt_str: str) -> datetime:
    """
    Parse an ISO 8601 datetime string into a timezone-aware datetime (UTC).

    Accepts:
      - "2025-06-10T14:00:00"       → treated as UTC
      - "2025-06-10T14:00:00+05:30" → converted to UTC
      - "2025-06-10T14:00:00Z"      → UTC

    Raises ValueError with a helpful message if the string cannot be parsed.
    """
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(dt_str.strip(), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo(settings.hospital_timezone))
            return dt
        except ValueError:
            continue
    raise ValueError(
        f"Cannot parse datetime string: {dt_str!r}. "
        "Use ISO 8601 format, e.g. '2025-06-10T14:00:00'."
    )


def _format_event_for_llm(event: dict) -> str:
    """Convert a raw Google Calendar event dict into a readable string for the LLM."""
    summary = event.get("summary", "Untitled")
    description = event.get("description", "")
    event_id = event.get("id", "unknown")

    start_raw = event.get("start", {})
    start_str = start_raw.get("dateTime") or start_raw.get("date", "Unknown time")

    # Parse and reformat to a friendly string
    try:
        start_dt = _parse_datetime(start_str).astimezone(ZoneInfo(settings.hospital_timezone))
        start_human = start_dt.strftime("%A, %B %d at %I:%M %p %Z")
    except ValueError:
        start_human = start_str

    line = f"• {summary} — {start_human} (Event ID: {event_id})"
    if description:
        line += f"\n  Notes: {description}"
    return line


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@tool
def gcal_list_appointments(config: RunnableConfig, days_ahead: int = 7) -> str:
    """
    List upcoming appointments from the hospital Google Calendar.

    Use this when a patient asks "What are my upcoming appointments?",
    "Do I have any appointments this week?", or similar queries.

    Args:
        days_ahead: Number of days into the future to look (default: 7, max: 30).

    Returns:
        A formatted list of upcoming appointments with their Event IDs,
        or a message saying there are none.
    """
    patient_id = config.get("configurable", {}).get("patient_id")
    if not patient_id:
        thread_id = config.get("configurable", {}).get("thread_id", "")
        patient_id = thread_id.rsplit("_", 1)[0] if "_" in thread_id else thread_id

    days_ahead = max(1, min(days_ahead, 30))  # clamp to 1–30

    try:
        events = list_upcoming_events(days_ahead=days_ahead, patient_id=patient_id)
    except FileNotFoundError as exc:
        return (
            f"⚠️ Google Calendar is not configured yet: {exc}\n"
            "Please ask the administrator to complete the Google Calendar setup."
        )
    except Exception as exc:
        logger.error("gcal_list_appointments failed: %s", exc)
        return "Sorry, I was unable to retrieve calendar appointments at this time. Please try again shortly."

    if not events:
        return f"There are no appointments scheduled in the next {days_ahead} day(s)."

    lines = [f"Upcoming appointments in the next {days_ahead} day(s):\n"]
    for event in events:
        lines.append(_format_event_for_llm(event))

    return "\n".join(lines)


@tool
def gcal_book_appointment(
    config: RunnableConfig,
    patient_name: str,
    doctor_name: str,
    specialty: str,
    start_datetime: str,
    doctor_id: Optional[int] = None,
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
    patient_email: Optional[str] = None,
    notes: str = "",
) -> str:
    """
    Create a new appointment event in the hospital Google Calendar.

    Call this AFTER successfully booking via the book_appointment DB tool,
    to sync the confirmed appointment to Google Calendar.

    Args:
        patient_name:     Full name of the patient.
        doctor_name:      Full name of the doctor (without "Dr." prefix).
        specialty:        Medical specialty, e.g. "Cardiology".
        start_datetime:   ISO 8601 datetime string for appointment start,
                          e.g. "2025-06-10T14:00:00". Assumed to be in the hospital timezone if no offset given.
        doctor_id:        Internal Doctor.id from the booking step. Embeds into
                          the calendar event so availability checks can match the
                          right doctor without relying on name substrings.
        duration_minutes: Length of appointment in minutes (default: 30).
        patient_email:    Optional patient email to send a calendar invite to.
        notes:            Optional extra notes for the event description.

    Returns:
        A confirmation message with the Google Calendar Event ID, which can be
        used later to reschedule or cancel the appointment.
    """
    patient_id = config.get("configurable", {}).get("patient_id")
    if not patient_id:
        thread_id = config.get("configurable", {}).get("thread_id", "")
        patient_id = thread_id.rsplit("_", 1)[0] if "_" in thread_id else thread_id

    try:
        start_dt = _parse_datetime(start_datetime)
    except ValueError as exc:
        return f"❌ Invalid start_datetime: {exc}"

    end_dt = start_dt + timedelta(minutes=max(15, duration_minutes))

    summary = f"Appointment – {patient_name} with Dr. {doctor_name} ({specialty})"
    description = f"Patient: {patient_name}\nDoctor: Dr. {doctor_name}\nSpecialty: {specialty}"
    if notes:
        description += f"\nNotes: {notes}"

    try:
        event_id = create_event(
            summary=summary,
            start_dt=start_dt,
            end_dt=end_dt,
            description=description,
            attendee_email=patient_email,
            patient_id=patient_id,
            doctor_id=doctor_id,
        )
    except FileNotFoundError as exc:
        return (
            f"⚠️ Google Calendar is not configured: {exc}\n"
            "The appointment was recorded in our database but could not be added to Google Calendar."
        )
    except Exception as exc:
        logger.error("gcal_book_appointment failed: %s", exc)
        return (
            "⚠️ The appointment was booked in our database, but could not be synced to "
            "Google Calendar due to a temporary error. Please inform the administrator."
        )

    start_human = start_dt.astimezone(ZoneInfo(settings.hospital_timezone)).strftime("%A, %B %d at %I:%M %p %Z")
    return (
        f"✅ Appointment added to Google Calendar!\n"
        f"  Patient: {patient_name}\n"
        f"  Doctor: Dr. {doctor_name} ({specialty})\n"
        f"  Time: {start_human} ({duration_minutes} minutes)\n"
        f"  Calendar Event ID: {event_id}\n"
        f"  (Save this Event ID to reschedule or cancel later)"
    )


@tool
def gcal_edit_appointment(
    event_id: str,
    new_start_datetime: Optional[str] = None,
    new_duration_minutes: Optional[int] = None,
    new_summary: Optional[str] = None,
    new_notes: Optional[str] = None,
) -> str:
    """
    Reschedule or update an existing appointment in Google Calendar.

    Use this when a patient says "Move my appointment to...", "Change my appointment time",
    or "Update the notes on my appointment".

    Args:
        event_id:             The Google Calendar Event ID (from gcal_book_appointment or
                              gcal_list_appointments). Required.
        new_start_datetime:   New ISO 8601 start datetime, e.g. "2025-06-12T10:00:00".
                              Provide only if rescheduling.
        new_duration_minutes: New duration in minutes. Requires new_start_datetime.
        new_summary:          New title/summary for the event (optional).
        new_notes:            New description/notes (optional).

    Returns:
        A confirmation of what was updated, or an error message.
    """
    if not event_id or not event_id.strip():
        return "❌ event_id is required to edit an appointment. Use gcal_list_appointments to find it."

    new_start_dt: Optional[datetime] = None
    new_end_dt: Optional[datetime] = None

    if new_start_datetime:
        try:
            new_start_dt = _parse_datetime(new_start_datetime)
        except ValueError as exc:
            return f"❌ Invalid new_start_datetime: {exc}"

        duration = new_duration_minutes or DEFAULT_DURATION_MINUTES
        new_end_dt = new_start_dt + timedelta(minutes=max(15, duration))

    try:
        update_event(
            event_id=event_id.strip(),
            summary=new_summary,
            start_dt=new_start_dt,
            end_dt=new_end_dt,
            description=new_notes,
        )
    except FileNotFoundError as exc:
        return f"⚠️ Google Calendar is not configured: {exc}"
    except Exception as exc:
        logger.error("gcal_edit_appointment failed for event_id=%s: %s", event_id, exc)
        return f"❌ Could not update the appointment (Event ID: {event_id}). Please try again or contact the administrator."

    changes = []
    if new_start_dt:
        changes.append(f"New time: {new_start_dt.astimezone(ZoneInfo('Asia/Kolkata')).strftime('%A, %B %d at %I:%M %p %Z')}")
    if new_summary:
        changes.append(f"New title: {new_summary}")
    if new_notes:
        changes.append(f"Notes updated")

    if not changes:
        return "No changes were provided — the appointment was not modified."

    return (
        f"✅ Appointment updated in Google Calendar!\n"
        f"  Event ID: {event_id}\n"
        + "\n".join(f"  {c}" for c in changes)
    )


@tool
def gcal_cancel_appointment(event_id: str, reason: str = "") -> str:
    """
    Cancel (delete) an appointment from Google Calendar.

    Use this when a patient says "Cancel my appointment" and provides or
    confirms the Event ID. Always confirm with the patient before calling this.

    Args:
        event_id: The Google Calendar Event ID to cancel. Required.
        reason:   Optional cancellation reason (for logging).

    Returns:
        Confirmation of cancellation or an error message.
    """
    if not event_id or not event_id.strip():
        return "❌ event_id is required. Use gcal_list_appointments to find the Event ID."

    try:
        delete_event(event_id.strip())
    except FileNotFoundError as exc:
        return f"⚠️ Google Calendar is not configured: {exc}"
    except Exception as exc:
        logger.error("gcal_cancel_appointment failed for event_id=%s: %s", event_id, exc)
        return f"❌ Could not cancel appointment (Event ID: {event_id}). Please try again or contact the administrator."

    log_msg = f"Appointment {event_id} cancelled"
    if reason:
        log_msg += f" — reason: {reason}"
    logger.info(log_msg)

    return (
        f"✅ Appointment cancelled successfully.\n"
        f"  Event ID: {event_id} has been removed from Google Calendar."
    )
