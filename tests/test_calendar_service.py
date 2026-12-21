from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from google.auth.exceptions import RefreshError

from app.services.calendar_service import CalendarUnavailable, GoogleCalendar, get_owner_calendar


def _service_returning(items=None, error=None):
    service = MagicMock()
    req = service.events.return_value.list.return_value
    if error:
        req.execute.side_effect = error
    else:
        req.execute.return_value = {"items": items or []}
    return service


START = datetime(2027, 1, 4, tzinfo=UTC)
END = datetime(2027, 1, 5, tzinfo=UTC)


def test_list_busy_filters():
    items = [
        {
            "start": {"dateTime": "2027-01-04T10:00:00+05:30"},
            "end": {"dateTime": "2027-01-04T11:00:00+05:30"},
        },
        {
            "start": {"dateTime": "2027-01-04T12:00:00+05:30"},
            "end": {"dateTime": "2027-01-04T13:00:00+05:30"},
            "transparency": "transparent",
        },
        {
            "start": {"dateTime": "2027-01-04T14:00:00+05:30"},
            "end": {"dateTime": "2027-01-04T15:00:00+05:30"},
            "attendees": [{"self": True, "responseStatus": "declined"}],
        },
        {"start": {"date": "2027-01-04"}, "end": {"date": "2027-01-05"}},
    ]
    busy = GoogleCalendar(_service_returning(items)).list_busy(START, END)
    assert len(busy) == 1
    s, e = busy[0]
    assert s.tzinfo is not None
    assert s == datetime(2027, 1, 4, 4, 30, tzinfo=UTC)
    assert e == datetime(2027, 1, 4, 5, 30, tzinfo=UTC)


def test_no_token_raises(db):
    with pytest.raises(CalendarUnavailable):
        get_owner_calendar(db)


def test_invalid_grant_raises():
    cal = GoogleCalendar(_service_returning(error=RefreshError("invalid_grant")))
    with pytest.raises(CalendarUnavailable):
        cal.list_busy(START, END)


def test_create_event_sends_invite_when_attendee():
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = {"id": "e1", "htmlLink": "L"}
    ev = GoogleCalendar(service).create_event("Interview — Riya", START, END, "d", "riya@example.com")
    assert ev["id"] == "e1"
    kwargs = service.events.return_value.insert.call_args.kwargs
    assert kwargs["sendUpdates"] == "all"
    assert kwargs["body"]["attendees"] == [{"email": "riya@example.com"}]
