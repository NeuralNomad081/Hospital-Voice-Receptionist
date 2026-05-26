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

Credentials are loaded from `GOOGLE_CREDENTIALS_JSON` (raw or base64-encoded
JSON) when set — preferred for serverless. Falls back to the
`GOOGLE_CREDENTIALS_FILE` path for local dev.
"""

import base64
import binascii
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.cache import get_redis_client
from app.config import settings

logger = logging.getLogger(__name__)

_SCOPES = ["https://www.googleapis.com/auth/calendar"]

# Maintain a per-cache-prefix index in Redis so we can invalidate without KEYS scan.
_CACHE_PREFIX = "calendar"
_INDEX_KEY = "calendar_keys_index"
_CACHE_TTL_SECONDS = 300


def _load_service_account_info() -> dict:
    """
    Resolve service-account credentials in priority order:
      1. GOOGLE_CREDENTIALS_JSON env (raw JSON or base64-encoded JSON).
      2. GOOGLE_CREDENTIALS_FILE path on disk.
    """
    raw = (settings.google_credentials_json or "").strip()
    if raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        try:
            decoded = base64.b64decode(raw, validate=True).decode("utf-8")
            return json.loads(decoded)
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("GOOGLE_CREDENTIALS_JSON is not valid JSON or base64-JSON.") from exc

    creds_path = settings.google_credentials_file
    if not os.path.isabs(creds_path):
        creds_path = os.path.join(os.getcwd(), creds_path)
    if not os.path.exists(creds_path):
        raise FileNotFoundError(
            f"Google Calendar credentials not found at: {creds_path}. "
            "Set GOOGLE_CREDENTIALS_JSON (preferred) or GOOGLE_CREDENTIALS_FILE."
        )
    with open(creds_path, "r", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def get_calendar_service():
    """Authenticated Google Calendar API service, cached for the process lifetime."""
    info = _load_service_account_info()
    credentials = service_account.Credentials.from_service_account_info(info, scopes=_SCOPES)
    # cache_discovery=False because the file-based discovery cache requires
    # oauth2client<4.0.0, which we don't ship. The googleapiclient service object
    # itself is cached for the process lifetime via `lru_cache` on this function,
    # so the discovery doc is only fetched once per worker anyway.
    service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    logger.info("Google Calendar service initialised (calendar_id=%s).", settings.google_calendar_id)
    return service


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _cache_get(key: str):
    client = get_redis_client()
    if client is None:
        return None
    try:
        cached = client.get(key)
        return json.loads(cached) if cached else None
    except Exception as exc:
        logger.warning("Redis read failed for %s: %s", key, exc)
        return None


def _cache_set(key: str, value, ttl: int = _CACHE_TTL_SECONDS) -> None:
    client = get_redis_client()
    if client is None:
        return
    try:
        client.setex(key, ttl, json.dumps(value))
        client.sadd(_INDEX_KEY, key)
    except Exception as exc:
        logger.warning("Redis write failed for %s: %s", key, exc)


def _cache_invalidate(prefix: str) -> None:
    """Delete every tracked key with the given prefix without a KEYS scan."""
    client = get_redis_client()
    if client is None:
        return
    try:
        tracked = client.smembers(_INDEX_KEY)
        to_delete = [k for k in (tracked or set()) if k.decode("utf-8").startswith(prefix)]
        if to_delete:
            client.delete(*to_delete)
            client.srem(_INDEX_KEY, *to_delete)
    except Exception as exc:
        logger.warning("Redis cache invalidation failed for prefix %s: %s", prefix, exc)


# ---------------------------------------------------------------------------
# Public CRUD functions
# ---------------------------------------------------------------------------

def list_upcoming_events(days_ahead: int = 7, patient_id: Optional[str] = None) -> list[dict]:
    """Return events in the hospital calendar for the next `days_ahead` days."""
    now = datetime.now(timezone.utc)
    time_max = now + timedelta(days=days_ahead)

    scope = patient_id or "global"
    cache_key = f"{_CACHE_PREFIX}:{scope}:{days_ahead}"
    cached = _cache_get(cache_key)
    if cached is not None:
        logger.debug("list_upcoming_events cache hit (%s)", cache_key)
        return cached

    service = get_calendar_service()
    try:
        kwargs = dict(
            calendarId=settings.google_calendar_id,
            timeMin=_iso(now),
            timeMax=_iso(time_max),
            singleEvents=True,
            orderBy="startTime",
            maxResults=50,
        )
        if patient_id:
            kwargs["privateExtendedProperty"] = f"patient_id={patient_id}"

        result = service.events().list(**kwargs).execute()
        events = result.get("items", [])
        logger.info("list_upcoming_events: %d events returned", len(events))
        _cache_set(cache_key, events)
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
    patient_id: Optional[str] = None,
    doctor_id: Optional[int] = None,
) -> str:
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
                {"method": "email", "minutes": 24 * 60},
                {"method": "popup", "minutes": 60},
            ],
        },
    }
    if attendee_email:
        event_body["attendees"] = [{"email": attendee_email}]

    private_props: dict = {}
    if patient_id:
        private_props["patient_id"] = patient_id
    if doctor_id is not None:
        private_props["doctor_id"] = str(doctor_id)
    if private_props:
        event_body["extendedProperties"] = {"private": private_props}

    try:
        created = service.events().insert(calendarId=settings.google_calendar_id, body=event_body).execute()
        event_id = created.get("id", "")
        logger.info("create_event: created event id=%s", event_id)

        if patient_id:
            _cache_invalidate(f"{_CACHE_PREFIX}:{patient_id}:")
        _cache_invalidate(f"{_CACHE_PREFIX}:global:")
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
        updated = service.events().patch(
            calendarId=settings.google_calendar_id, eventId=event_id, body=patch_body
        ).execute()
        logger.info("update_event: updated event id=%s", event_id)
        _cache_invalidate(f"{_CACHE_PREFIX}:")
        return updated.get("id", event_id)
    except HttpError as exc:
        logger.error("Google Calendar API error in update_event: %s", exc)
        raise


def delete_event(event_id: str) -> None:
    service = get_calendar_service()
    try:
        service.events().delete(calendarId=settings.google_calendar_id, eventId=event_id).execute()
        logger.info("delete_event: deleted event id=%s", event_id)
        _cache_invalidate(f"{_CACHE_PREFIX}:")
    except HttpError as exc:
        logger.error("Google Calendar API error in delete_event: %s", exc)
        raise
