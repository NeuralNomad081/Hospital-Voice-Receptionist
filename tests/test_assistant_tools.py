from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from app.config import settings
from app.graph.nodes import build_system_prompt
from app.services.booking import BookingResult
from app.tools import assistant_tools as at

CFG = {"configurable": {"call_id": 7, "caller_e164": "+919876543210"}}
ARGS = {"start": "2027-01-04T15:00:00", "duration_minutes": 30, "caller_name": "Asha", "purpose": "Intro"}


@pytest.fixture(autouse=True)
def no_io():
    with patch.object(at, "SessionLocal"), patch.object(at, "get_owner_calendar"):
        yield


def test_request_booking_notifies():
    with (
        patch.object(at, "create_pending", return_value=BookingResult(True, "pending", pending_id=42)),
        patch.object(at, "notify_pending") as notify,
    ):
        out = at.request_booking.invoke(ARGS, config=CFG)
    notify.assert_called_once_with(42)
    assert "approve" in out.lower()


def test_naive_iso_is_owner_tz():
    with patch.object(at, "book_now", return_value=BookingResult(True, "booked")) as bn:
        at.book_event.invoke(ARGS, config=CFG)
    start = bn.call_args.args[3]
    assert start == datetime(2027, 1, 4, 15, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert bn.call_args.args[2] == 7


def test_calendar_down_fallback():
    with (
        patch.object(at, "book_now", return_value=BookingResult(False, "calendar_unavailable")),
        patch.object(at, "notify_calendar_down") as down,
    ):
        out = at.book_event.invoke(ARGS, config=CFG)
    assert out == at.CALENDAR_FALLBACK
    down.assert_called_once()


def test_not_free_offers_alternatives():
    alt = datetime(2027, 1, 4, 16, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    with (
        patch.object(at, "book_now", return_value=BookingResult(False, "not_free")),
        patch.object(at, "offer_slots", return_value=[(alt, alt)]),
    ):
        out = at.book_event.invoke(ARGS, config=CFG)
    assert "isn't free" in out
    assert "04:00 PM" in out


def test_bad_time_string():
    out = at.book_event.invoke({**ARGS, "start": "tomorrow 3pm"}, config=CFG)
    assert "iso" in out.lower()


def test_prompt_unknown_mentions_approval_and_first_name_only(monkeypatch):
    monkeypatch.setattr(settings, "owner_first_name", "Alex")
    monkeypatch.setattr(settings, "owner_phone", "+919999900000")
    p = build_system_prompt("unknown", None, datetime(2027, 1, 4, 9, tzinfo=ZoneInfo("Asia/Kolkata")))
    assert "Alex" in p
    assert "approve" in p.lower()
    assert "+919999900000" not in p and "9999900000" not in p
    assert "Hinglish" in p
    assert "Monday, 04 January 2027" in p
