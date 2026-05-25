"""
calendar_service.py
Low-level Google Calendar API wrapper using a Service Account.

Public API
----------
get_calendar_service()        → authenticated googleapiclient Resource
list_upcoming_events(days)    → list[dict]  (raw event dicts from the API)
create_event(...)             → str  (event ID)
update_event(event_id, ...)   → str  (event ID)
delete_event(event_id)        → None

Setup
-----
1. In Google Cloud Console create a Service Account and download its JSON key.
2. Save the key as `credentials.json` in the project root (or set GOOGLE_CREDENTIALS_FILE).
3. Share the hospital calendar with the service account's email address
   (give it "Make changes to events" permission).
4. Set GOOGLE_CALENDAR_ID in .env to the target calendar's ID.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.config import settings

logger = logging.getLogger(__name__)

# Scopes required for full calendar read/write access
_SCOPES = ["https://www.googleapis.com/auth/calendar"]


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def get_calendar_service():
    """
    Build and return an authenticated Google Calendar API service object.

    Uses a Service Account JSON key file specified by settings.google_credentials_file.
    The result is cached for the lifetime of the process — no repeated I/O.

    Raises:
        FileNotFoundError: if the credentials file does not exist.
        google.auth.exceptions.MalformedError: if the JSON is not a valid service account key.
    """
    creds_path = settings.google_credentials_file

    # Resolve relative paths from the project root (cwd)
    if not os.path.isabs(creds_path):
        creds_path = os.path.join(os.getcwd(), creds_path)

    if not os.path.exists(creds_path):
        raise FileNotFoundError(
            f"Google Calendar credentials file not found at: {creds_path}\n"
            "Please download a Service Account JSON key from Google Cloud Console and "
            "set GOOGLE_CREDENTIALS_FILE in your .env file."
        )

    credentials = service_account.Credentials.from_service_account_file(
        creds_path, scopes=_SCOPES
    )
    service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    logger.info("Google Calendar service initialised (calendar_id=%s)", settings.google_calendar_id)
    return service


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _iso(dt: datetime) -> str:
    """Convert a datetime to RFC 3339 string (UTC-aware)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


# ---------------------------------------------------------------------------
# Public CRUD functions
# ---------------------------------------------------------------------------

def list_upcoming_events(days_ahead: int = 7) -> list[dict]:
    """
    Return all events in the hospital calendar for the next `days_ahead` days.

    Each returned dict has keys:
        id, summary, description, start, end, htmlLink
    """
    service = get_calendar_service()
    now = datetime.now(timezone.utc)
    time_max = now + timedelta(days=days_ahead)

    try:
        result = (
            service.events()
            .list(
                calendarId=settings.google_calendar_id,
                timeMin=_iso(now),
                timeMax=_iso(time_max),
                singleEvents=True,
                orderBy="startTime",
                maxResults=20,
            )
            .execute()
        )
        events = result.get("items", [])
        logger.info("list_upcoming_events: %d events returned", len(events))
        return events
    except HttpError as exc:
        logger.error("Google Calendar API error in list_upcoming_events: %s", exc)
        raise


def create_event(
    summary: str,
    start_dt: datetime,
    end_dt: datetime,
    description: str = "",
    location: str = "City General Hospital",
    attendee_email: Optional[str] = None,
) -> str:
    """
    Create a new calendar event.

    Args:
        summary:        Event title, e.g. "Appointment – Dr. Smith (Cardiology)"
        start_dt:       Start datetime (timezone-aware preferred).
        end_dt:         End datetime.
        description:    Optional notes / booking details.
        location:       Defaults to the hospital name.
        attendee_email: Optional patient email to invite.

    Returns:
        The new event's Google Calendar event ID (str).
    """
    service = get_calendar_service()

    event_body: dict = {
        "summary": summary,
        "description": description,
        "location": location,
        "start": {"dateTime": _iso(start_dt), "timeZone": "UTC"},
        "end": {"dateTime": _iso(end_dt), "timeZone": "UTC"},
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "email", "minutes": 24 * 60},   # 1 day before
                {"method": "popup", "minutes": 60},         # 1 hour before
            ],
        },
    }

    if attendee_email:
        event_body["attendees"] = [{"email": attendee_email}]

    try:
        created = (
            service.events()
            .insert(calendarId=settings.google_calendar_id, body=event_body)
            .execute()
        )
        event_id = created.get("id", "")
        logger.info("create_event: created event id=%s summary=%r", event_id, summary)
        return event_id
    except HttpError as exc:
        logger.error("Google Calendar API error in create_event: %s", exc)
        raise


def update_event(
    event_id: str,
    summary: Optional[str] = None,
    start_dt: Optional[datetime] = None,
    end_dt: Optional[datetime] = None,
    description: Optional[str] = None,
) -> str:
    """
    Patch an existing calendar event with the provided fields.
    Only non-None arguments are applied (partial update).

    Args:
        event_id:    Google Calendar event ID to update.
        summary:     New event title (optional).
        start_dt:    New start datetime (optional).
        end_dt:      New end datetime (optional).
        description: New description/notes (optional).

    Returns:
        The updated event's ID (same as event_id).
    """
    service = get_calendar_service()

    patch_body: dict = {}
    if summary is not None:
        patch_body["summary"] = summary
    if description is not None:
        patch_body["description"] = description
    if start_dt is not None:
        patch_body["start"] = {"dateTime": _iso(start_dt), "timeZone": "UTC"}
    if end_dt is not None:
        patch_body["end"] = {"dateTime": _iso(end_dt), "timeZone": "UTC"}

    if not patch_body:
        logger.warning("update_event called with no changes for event_id=%s", event_id)
        return event_id

    try:
        updated = (
            service.events()
            .patch(
                calendarId=settings.google_calendar_id,
                eventId=event_id,
                body=patch_body,
            )
            .execute()
        )
        logger.info("update_event: updated event id=%s", event_id)
        return updated.get("id", event_id)
    except HttpError as exc:
        logger.error("Google Calendar API error in update_event: %s", exc)
        raise


def delete_event(event_id: str) -> None:
    """
    Delete (cancel) a calendar event by its ID.

    Args:
        event_id: Google Calendar event ID to delete.
    """
    service = get_calendar_service()
    try:
        service.events().delete(
            calendarId=settings.google_calendar_id,
            eventId=event_id,
        ).execute()
        logger.info("delete_event: deleted event id=%s", event_id)
    except HttpError as exc:
        logger.error("Google Calendar API error in delete_event: %s", exc)
        raise
