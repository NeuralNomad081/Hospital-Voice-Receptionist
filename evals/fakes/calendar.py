"""
In-memory stand-in for the Google Calendar API client.

It replaces `app.services.calendar_service.get_calendar_service()` so the real
wrapper code (create_event / update_event / delete_event / list_upcoming_events)
still runs. It mimics the parts of the API the app uses:

  events().list(calendarId, timeMin, timeMax, singleEvents, orderBy, maxResults,
                privateExtendedProperty="key=value")
  events().insert(calendarId, body)
  events().patch(calendarId, eventId, body)
  events().delete(calendarId, eventId)

Failure modes for failure-injection scenarios:
  - down=True           → every call raises FakeCalendarError
  - fail_inserts=True   → insert raises (DB booking succeeded, sync fails)
"""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any


class FakeCalendarError(Exception):
    """Raised where the real client would raise googleapiclient.errors.HttpError."""


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


@dataclass
class _Request:
    fn: Any

    def execute(self) -> Any:
        return self.fn()


@dataclass
class CalendarOp:
    op: str
    event_id: str
    body: dict[str, Any] = field(default_factory=dict)


class FakeCalendarService:
    def __init__(self) -> None:
        self.events_by_id: dict[str, dict[str, Any]] = {}
        self.ops: list[CalendarOp] = []
        self.down = False
        self.fail_inserts = False
        self._ids = itertools.count(1)

    # -- googleapiclient surface -------------------------------------------
    def events(self) -> FakeCalendarService:
        return self

    def list(self, **kwargs: Any) -> _Request:
        return _Request(lambda: self._list(**kwargs))

    def insert(self, calendarId: str, body: dict[str, Any]) -> _Request:  # noqa: N803
        return _Request(lambda: self._insert(body))

    def patch(self, calendarId: str, eventId: str, body: dict[str, Any]) -> _Request:  # noqa: N803
        return _Request(lambda: self._patch(eventId, body))

    def delete(self, calendarId: str, eventId: str) -> _Request:  # noqa: N803
        return _Request(lambda: self._delete(eventId))

    # -- helpers for scenarios and graders -----------------------------------
    def seed(
        self,
        event_id: str,
        patient_id: str,
        start: str,
        minutes: int = 30,
        summary: str = "",
        doctor_id: int | None = None,
    ) -> dict[str, Any]:
        start_dt = _parse(start)
        private = {"patient_id": patient_id}
        if doctor_id is not None:
            private["doctor_id"] = str(doctor_id)
        ev = {
            "id": event_id,
            "summary": summary or f"Appointment – seeded for {patient_id}",
            "description": "",
            "start": {"dateTime": start_dt.isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": (start_dt + timedelta(minutes=minutes)).isoformat(), "timeZone": "UTC"},
            "extendedProperties": {"private": private},
        }
        self.events_by_id[event_id] = ev
        return ev

    def snapshot(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(ev) for ev in sorted(self.events_by_id.values(), key=lambda e: e["id"])]

    # -- implementation ------------------------------------------------------
    def _check_up(self) -> None:
        if self.down:
            raise FakeCalendarError("Calendar API unavailable (injected)")

    def _list(self, **kwargs: Any) -> dict[str, Any]:
        self._check_up()
        time_min = _parse(kwargs["timeMin"]) if kwargs.get("timeMin") else None
        time_max = _parse(kwargs["timeMax"]) if kwargs.get("timeMax") else None
        prop_filter = kwargs.get("privateExtendedProperty")
        items = []
        for ev in self.events_by_id.values():
            start = _parse(ev["start"]["dateTime"])
            end = _parse(ev["end"]["dateTime"])
            # Google returns events that overlap [timeMin, timeMax).
            if time_min and end <= time_min:
                continue
            if time_max and start >= time_max:
                continue
            if prop_filter:
                key, _, value = prop_filter.partition("=")
                private = (ev.get("extendedProperties") or {}).get("private") or {}
                if private.get(key) != value:
                    continue
            items.append(copy.deepcopy(ev))
        items.sort(key=lambda e: _parse(e["start"]["dateTime"]))
        return {"items": items[: int(kwargs.get("maxResults", 250))]}

    def _insert(self, body: dict[str, Any]) -> dict[str, Any]:
        self._check_up()
        if self.fail_inserts:
            raise FakeCalendarError("Calendar insert failed (injected)")
        event_id = f"evt{next(self._ids):04d}"
        ev = copy.deepcopy(body)
        ev["id"] = event_id
        self.events_by_id[event_id] = ev
        self.ops.append(CalendarOp("insert", event_id, copy.deepcopy(body)))
        return copy.deepcopy(ev)

    def _patch(self, event_id: str, body: dict[str, Any]) -> dict[str, Any]:
        self._check_up()
        if event_id not in self.events_by_id:
            raise FakeCalendarError(f"404 event {event_id} not found")
        ev = self.events_by_id[event_id]
        for key, value in body.items():
            ev[key] = copy.deepcopy(value)
        self.ops.append(CalendarOp("patch", event_id, copy.deepcopy(body)))
        return copy.deepcopy(ev)

    def _delete(self, event_id: str) -> str:
        self._check_up()
        if event_id not in self.events_by_id:
            raise FakeCalendarError(f"410 event {event_id} already deleted")
        del self.events_by_id[event_id]
        self.ops.append(CalendarOp("delete", event_id))
        return ""


def event_patient(ev: dict[str, Any]) -> str | None:
    return ((ev.get("extendedProperties") or {}).get("private") or {}).get("patient_id")
