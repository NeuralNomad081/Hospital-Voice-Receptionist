from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.db.models import Call, PendingBooking
from app.services import booking
from tests.fakes import FakeCalendar

IST = ZoneInfo("Asia/Kolkata")
MON = datetime(2027, 1, 4, tzinfo=IST)
NOW = MON.replace(hour=8)


def at(h, m=0, day=MON):
    return day.replace(hour=h, minute=m)


@pytest.fixture
def cal():
    return FakeCalendar()


def _pending(db, cal, start, call_id=None):
    return booking.create_pending(db, cal, call_id, start, 30, "Asha", "+919876543210", "Intro call",
                                  "asha@example.com", NOW)


def test_offer_excludes_pending_hold(db, cal):
    assert _pending(db, cal, at(10)).reason == "pending"
    slots = booking.offer_slots(db, cal, NOW)
    assert slots[0][0] == at(11)
    assert len(slots) == 3


def test_book_now_rejects_not_free(db, cal):
    res = booking.book_now(db, cal, None, at(9), 30, "Riya", "Interview", None, NOW)
    assert res.reason == "not_free" and not res.ok
    assert cal.events == []


def test_book_now_rejects_held_slot(db, cal):
    _pending(db, cal, at(15))
    res = booking.book_now(db, cal, None, at(15), 30, "Riya", "Interview", None, NOW)
    assert res.reason == "not_free"


def test_book_now_converts_ist_to_utc(db, cal):
    res = booking.book_now(db, cal, None, at(15), 30, "Riya", "Interview", None, NOW)
    assert res.ok and res.reason == "booked"
    assert cal.events[0]["start"] == datetime(2027, 1, 4, 9, 30, tzinfo=UTC)
    assert cal.events[0]["summary"] == "Interview — Riya"


def test_book_now_sets_outcome(db, cal):
    call = Call(provider_call_id="c1", role="known")
    db.add(call)
    db.commit()
    booking.book_now(db, cal, call.id, at(15), 30, "Riya", "Interview", None, NOW)
    db.refresh(call)
    assert call.outcome == "booked"


def test_create_pending_sets_outcome_and_stores_utc_times(db, cal):
    call = Call(provider_call_id="c2", role="unknown")
    db.add(call)
    db.commit()
    res = _pending(db, cal, at(15), call.id)
    db.refresh(call)
    assert call.outcome == "pending"
    pb = db.get(PendingBooking, res.pending_id)
    assert pb.status == "pending"
    assert cal.events == []


def test_approve_twice(db, cal):
    pid = _pending(db, cal, at(15)).pending_id
    assert booking.approve_pending(db, cal, pid, NOW) == "approved"
    assert db.get(PendingBooking, pid).event_id == "ev1"
    assert booking.approve_pending(db, cal, pid, NOW) == "already_decided"
    assert len(cal.events) == 1
    assert cal.events[0]["attendee"] == "asha@example.com"


def test_approve_expired(db, cal):
    pid = _pending(db, cal, at(15, day=MON + timedelta(days=2))).pending_id
    assert booking.approve_pending(db, cal, pid, NOW + timedelta(hours=25)) == "expired"
    assert db.get(PendingBooking, pid).status == "expired"


def test_approve_slot_taken(db, cal):
    pid = _pending(db, cal, at(15)).pending_id
    cal.busy.append((at(15), at(16)))
    assert booking.approve_pending(db, cal, pid, NOW) == "slot_taken"
    assert db.get(PendingBooking, pid).status == "pending"


def test_decline(db, cal):
    pid = _pending(db, cal, at(15)).pending_id
    assert booking.decline_pending(db, pid, NOW) == "declined"
    assert booking.decline_pending(db, pid, NOW) == "already_decided"


def test_expired_hold_frees_slot(db, cal):
    _pending(db, cal, at(15, day=MON + timedelta(days=2)))
    later = NOW + timedelta(hours=25)
    assert booking.expire_stale_pending(db, later) == 1
    assert booking.held_intervals(db, later) == []


def test_calendar_unavailable(db):
    res = booking.book_now(db, FakeCalendar(unavailable=True), None, at(15), 30, "R", "x", None, NOW)
    assert res.reason == "calendar_unavailable"
    assert booking.offer_slots(db, FakeCalendar(unavailable=True), NOW) is None
