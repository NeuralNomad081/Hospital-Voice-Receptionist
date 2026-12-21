"""Test doubles."""

from datetime import datetime

from app.services.calendar_service import CalendarUnavailable


class FakeCalendar:
    """In-memory CalendarPort."""

    def __init__(self, busy=None, unavailable: bool = False):
        self.busy = list(busy or [])
        self.events: list[dict] = []
        self.unavailable = unavailable

    def list_busy(self, start: datetime, end: datetime):
        if self.unavailable:
            raise CalendarUnavailable("fake")
        all_busy = self.busy + [(e["start"], e["end"]) for e in self.events]
        return [b for b in all_busy if b[0] < end and start < b[1]]

    def create_event(self, summary, start, end, description, attendee_email):
        if self.unavailable:
            raise CalendarUnavailable("fake")
        ev = {
            "id": f"ev{len(self.events) + 1}",
            "htmlLink": "https://cal/x",
            "summary": summary,
            "start": start,
            "end": end,
            "description": description,
            "attendee": attendee_email,
        }
        self.events.append(ev)
        return ev
