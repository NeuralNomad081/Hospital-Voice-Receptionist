"""
calendar_service.py
Google Calendar access as the owner (OAuth refresh token), behind a small port.

  CalendarPort        : what the booking service needs (list_busy, create_event)
  GoogleCalendar      : Google-backed implementation; also list/update/delete for owner tools
  get_owner_calendar  : builds a GoogleCalendar from the stored, encrypted refresh token
  CalendarUnavailable : no token, or Google rejected it (revoked/expired)

Busy lookups are not cached: bookings re-validate against fresh calendar data.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Protocol

from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.config import settings
from app.db.models import get_owner_settings
from app.services.crypto import decrypt
from app.services.google_oauth import SCOPES, TOKEN_URI
from app.services.scheduling import Interval

logger = logging.getLogger(__name__)


class CalendarUnavailable(Exception):
    """The owner's calendar cannot be reached (not connected, or token revoked)."""


class CalendarPort(Protocol):
    def list_busy(self, start: datetime, end: datetime) -> list[Interval]: ...

    def create_event(
        self, summary: str, start: datetime, end: datetime, description: str, attendee_email: str | None
    ) -> dict: ...


def _parse(dt_str: str) -> datetime:
    dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class GoogleCalendar:
    def __init__(self, service, calendar_id: str = "primary"):
        self._service = service
        self._calendar_id = calendar_id

    def _execute(self, request):
        try:
            return request.execute()
        except RefreshError as exc:
            raise CalendarUnavailable("Google token rejected") from exc
        except HttpError as exc:
            if exc.resp is not None and exc.resp.status in (401, 403):
                raise CalendarUnavailable(f"Google returned {exc.resp.status}") from exc
            raise

    def _events(self, start: datetime, end: datetime) -> list[dict]:
        req = self._service.events().list(
            calendarId=self._calendar_id,
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=250,
        )
        return self._execute(req).get("items", [])

    def list_busy(self, start: datetime, end: datetime) -> list[Interval]:
        busy: list[Interval] = []
        for ev in self._events(start, end):
            if "dateTime" not in ev.get("start", {}):
                continue  # all-day event
            if ev.get("transparency") == "transparent":
                continue
            me = next((a for a in ev.get("attendees", []) if a.get("self")), None)
            if me and me.get("responseStatus") == "declined":
                continue
            busy.append((_parse(ev["start"]["dateTime"]), _parse(ev["end"]["dateTime"])))
        return busy

    def create_event(
        self, summary: str, start: datetime, end: datetime, description: str, attendee_email: str | None
    ) -> dict:
        body = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
        }
        kwargs = {"calendarId": self._calendar_id, "body": body}
        if attendee_email:
            body["attendees"] = [{"email": attendee_email}]
            kwargs["sendUpdates"] = "all"
        return self._execute(self._service.events().insert(**kwargs))

    def list_upcoming(self, days_ahead: int = 7) -> list[dict]:
        now = datetime.now(UTC)
        return [
            e for e in self._events(now, now + timedelta(days=days_ahead)) if "dateTime" in e.get("start", {})
        ]

    def get_event(self, event_id: str) -> dict:
        return self._execute(self._service.events().get(calendarId=self._calendar_id, eventId=event_id))

    def update_event(self, event_id: str, fields: dict) -> dict:
        req = self._service.events().patch(
            calendarId=self._calendar_id, eventId=event_id, body=fields, sendUpdates="all"
        )
        return self._execute(req)

    def delete_event(self, event_id: str) -> None:
        self._execute(
            self._service.events().delete(calendarId=self._calendar_id, eventId=event_id, sendUpdates="all")
        )


def get_owner_calendar(db) -> GoogleCalendar:
    row = get_owner_settings(db)
    if not row.google_refresh_token_enc:
        raise CalendarUnavailable("Google Calendar is not connected")
    creds = Credentials(
        token=None,
        refresh_token=decrypt(row.google_refresh_token_enc),
        client_id=settings.google_oauth_client_id,
        client_secret=settings.google_oauth_client_secret,
        token_uri=TOKEN_URI,
        scopes=SCOPES,
    )
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    return GoogleCalendar(service, settings.google_calendar_id)
