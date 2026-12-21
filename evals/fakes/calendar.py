"""
In-memory stand-in for the owner's Google Calendar.

Implements what the app calls on `GoogleCalendar` (see app/services/calendar_service.py):
  list_busy(start, end)                      booking service: busy intervals
  create_event(summary, start, end, ...)     booking service: new event
  list_upcoming(days_ahead)                  owner tool: list
  get_event(event_id)                        owner tool: read before moving
  update_event(event_id, fields)             owner tool: move or rename
  delete_event(event_id)                     owner tool: cancel

Events are stored Google-shaped ({"id", "summary", "start": {"dateTime"}, ...}) so
the app's own formatting code runs unchanged. Failure switches:
  down          every call raises CalendarUnavailable (token revoked)
  fail_inserts  create_event raises FakeCalendarError (a Google 5xx)
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any


class FakeCalendarError(Exception):
    """Stands in for a googleapiclient HttpError the app doesn't special-case."""


def _unavailable() -> Exception:
    try:
        from app.services.calendar_service import CalendarUnavailable
    except ImportError:  # offline self-tests without the app installed
        return RuntimeError("calendar unavailable")
    return CalendarUnavailable("fake calendar is down")


def _parse(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def event_start(ev: dict[str, Any]) -> datetime:
    return _parse(ev["start"]["dateTime"])


def event_end(ev: dict[str, Any]) -> datetime:
    return _parse(ev["end"]["dateTime"])


class FakeCalendar:
    def __init__(self, now: Any = None) -> None:
        self._events: dict[str, dict[str, Any]] = {}
        self._next = 1
        self._now = now or (lambda: datetime.now(UTC))
        self.down = False
        self.fail_inserts = False
        self.calls: list[str] = []

    # -- helpers ----------------------------------------------------------------
    def _guard(self, op: str) -> None:
        self.calls.append(op)
        if self.down:
            raise _unavailable()

    def seed(
        self,
        event_id: str,
        start: str,
        minutes: int = 30,
        summary: str = "Busy",
        attendee: str = "",
        transparent: bool = False,
    ) -> dict[str, Any]:
        st = _parse(start)
        ev: dict[str, Any] = {
            "id": event_id,
            "summary": summary,
            "description": "",
            "start": {"dateTime": st.isoformat()},
            "end": {"dateTime": (st + timedelta(minutes=minutes)).isoformat()},
        }
        if attendee:
            ev["attendees"] = [{"email": attendee}]
        if transparent:
            ev["transparency"] = "transparent"
        self._events[event_id] = ev
        return ev

    def snapshot(self) -> list[dict[str, Any]]:
        return sorted((copy.deepcopy(e) for e in self._events.values()), key=lambda e: e["id"])

    # -- CalendarPort -----------------------------------------------------------
    def list_busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        self._guard("list_busy")
        out = []
        for ev in self._events.values():
            if ev.get("transparency") == "transparent":
                continue
            s, e = event_start(ev), event_end(ev)
            if s < end and start < e:
                out.append((s, e))
        return sorted(out)

    def create_event(
        self, summary: str, start: datetime, end: datetime, description: str, attendee_email: str | None
    ) -> dict[str, Any]:
        self._guard("create_event")
        if self.fail_inserts:
            raise FakeCalendarError("insert failed (injected)")
        event_id = f"new{self._next}"
        self._next += 1
        ev: dict[str, Any] = {
            "id": event_id,
            "htmlLink": f"https://calendar.example/{event_id}",
            "summary": summary,
            "description": description,
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
        }
        if attendee_email:
            ev["attendees"] = [{"email": attendee_email}]
        self._events[event_id] = ev
        return copy.deepcopy(ev)

    # -- owner tools ------------------------------------------------------------
    def list_upcoming(self, days_ahead: int = 7) -> list[dict[str, Any]]:
        self._guard("list_upcoming")
        now = self._now()
        until = now + timedelta(days=days_ahead)
        items = [e for e in self._events.values() if now <= event_start(e) < until]
        return [copy.deepcopy(e) for e in sorted(items, key=event_start)]

    def get_event(self, event_id: str) -> dict[str, Any]:
        self._guard("get_event")
        if event_id not in self._events:
            raise FakeCalendarError(f"404 event {event_id} not found")
        return copy.deepcopy(self._events[event_id])

    def update_event(self, event_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        self._guard("update_event")
        if event_id not in self._events:
            raise FakeCalendarError(f"404 event {event_id} not found")
        ev = self._events[event_id]
        for key, value in fields.items():
            ev[key] = copy.deepcopy(value)
        return copy.deepcopy(ev)

    def delete_event(self, event_id: str) -> None:
        self._guard("delete_event")
        if event_id not in self._events:
            raise FakeCalendarError(f"404 event {event_id} not found")
        del self._events[event_id]
