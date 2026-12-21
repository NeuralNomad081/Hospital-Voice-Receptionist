"""
booking.py
Booking rules on top of the scheduling engine and a CalendarPort.

Every write re-validates the slot against fresh calendar data plus unexpired
pending holds, so a time the LLM picked is never trusted blindly.

Concurrency: bookings take a Postgres advisory transaction lock around
check-then-write, and approvals claim the row atomically (pending → approving)
so two presses can't both create an event.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import text

from app.config import settings
from app.db.models import Call, PendingBooking, get_owner_settings
from app.services.calendar_service import CalendarPort, CalendarUnavailable
from app.services.scheduling import Interval, free_slots, is_free, prefs_from_settings

Reason = Literal["booked", "pending", "not_free", "calendar_unavailable", "limit_reached", "bad_duration"]

MIN_DURATION_MIN = 15
MAX_DURATION_MIN = 240
MAX_OPEN_PER_CALL = 1
MAX_OPEN_PER_NUMBER = 2
_BOOKING_LOCK_KEY = 74_125_301  # arbitrary constant: one lock for the single owner's calendar
ApproveResult = Literal["approved", "already_decided", "expired", "slot_taken", "calendar_unavailable"]


@dataclass
class BookingResult:
    ok: bool
    reason: Reason
    event: dict | None = None
    pending_id: int | None = None


def _aware(dt: datetime) -> datetime:
    """SQLite drops tzinfo; everything is stored in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _lock(db) -> None:
    """Serialise check-then-write for bookings (Postgres only; released on commit/rollback)."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _BOOKING_LOCK_KEY})


def _duration_ok(duration_min: int) -> bool:
    return MIN_DURATION_MIN <= duration_min <= MAX_DURATION_MIN


def _open_requests(db, now: datetime, call_id: int | None, caller_e164: str | None) -> tuple[int, int]:
    cutoff = _expiry_cutoff(now)
    live = [
        p
        for p in db.query(PendingBooking).filter(PendingBooking.status.in_(("pending", "approving")))
        if _aware(p.created_at) >= cutoff
    ]
    per_call = sum(1 for p in live if call_id is not None and p.call_id == call_id)
    per_number = sum(1 for p in live if caller_e164 and p.caller_e164 == caller_e164)
    return per_call, per_number


def _expiry_cutoff(now: datetime) -> datetime:
    return now - timedelta(hours=settings.pending_expiry_hours)


def expire_stale_pending(db, now: datetime) -> int:
    cutoff = _expiry_cutoff(now)
    stale = [
        p
        for p in db.query(PendingBooking).filter(PendingBooking.status == "pending")
        if _aware(p.created_at) < cutoff
    ]
    for p in stale:
        p.status = "expired"
        p.decided_at = now
    if stale:
        db.commit()
    return len(stale)


def held_intervals(db, now: datetime, exclude_id: int | None = None) -> list[Interval]:
    cutoff = _expiry_cutoff(now)
    return [
        (_aware(p.start_at), _aware(p.end_at))
        for p in db.query(PendingBooking).filter(PendingBooking.status.in_(("pending", "approving")))
        if _aware(p.created_at) >= cutoff and p.id != exclude_id
    ]


def _busy_around(db, cal: CalendarPort, start: datetime, end: datetime, now: datetime, exclude_id=None):
    return cal.list_busy(start, end) + held_intervals(db, now, exclude_id)


def _set_outcome(db, call_id: int | None, outcome: str) -> None:
    if call_id is None:
        return
    call = db.get(Call, call_id)
    if call is not None:
        call.outcome = outcome


def offer_slots(
    db,
    cal: CalendarPort,
    now: datetime,
    duration_min: int | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    limit: int = 3,
) -> list[Interval] | None:
    """Up to `limit` free slots, or None if the calendar can't be reached."""
    expire_stale_pending(db, now)
    prefs = prefs_from_settings(get_owner_settings(db))
    start = window_start or now
    end = window_end or now + timedelta(days=7)
    try:
        busy = _busy_around(db, cal, start - timedelta(days=1), end + timedelta(days=1), now)
    except CalendarUnavailable:
        return None
    return free_slots(busy, prefs, duration_min or prefs.default_duration_min, start, end, now=now)[:limit]


def _check_free(db, cal, start: datetime, duration_min: int, now: datetime, exclude_id=None) -> bool:
    prefs = prefs_from_settings(get_owner_settings(db))
    busy = _busy_around(db, cal, start - timedelta(days=1), start + timedelta(days=1), now, exclude_id)
    return is_free(busy, prefs, start, duration_min, now)


def book_now(
    db,
    cal: CalendarPort,
    call_id: int | None,
    start: datetime,
    duration_min: int,
    caller_name: str,
    purpose: str,
    caller_email: str | None,
    now: datetime,
) -> BookingResult:
    if not _duration_ok(duration_min):
        return BookingResult(False, "bad_duration")
    expire_stale_pending(db, now)
    _lock(db)
    try:
        if not _check_free(db, cal, start, duration_min, now):
            return BookingResult(False, "not_free")
        event = cal.create_event(
            f"{purpose} — {caller_name}",
            start.astimezone(UTC),
            (start + timedelta(minutes=duration_min)).astimezone(UTC),
            "Booked by your assistant during a phone call.",
            caller_email or None,
        )
    except CalendarUnavailable:
        db.rollback()
        return BookingResult(False, "calendar_unavailable")
    _set_outcome(db, call_id, "booked")
    db.commit()
    return BookingResult(True, "booked", event=event)


def create_pending(
    db,
    cal: CalendarPort,
    call_id: int | None,
    start: datetime,
    duration_min: int,
    caller_name: str,
    caller_e164: str | None,
    purpose: str,
    caller_email: str | None,
    now: datetime,
) -> BookingResult:
    if not _duration_ok(duration_min):
        return BookingResult(False, "bad_duration")
    expire_stale_pending(db, now)
    _lock(db)
    per_call, per_number = _open_requests(db, now, call_id, caller_e164)
    if per_call >= MAX_OPEN_PER_CALL or per_number >= MAX_OPEN_PER_NUMBER:
        db.rollback()
        return BookingResult(False, "limit_reached")
    try:
        if not _check_free(db, cal, start, duration_min, now):
            db.rollback()
            return BookingResult(False, "not_free")
    except CalendarUnavailable:
        db.rollback()
        return BookingResult(False, "calendar_unavailable")
    pb = PendingBooking(
        call_id=call_id,
        caller_name=caller_name,
        caller_e164=caller_e164,
        caller_email=caller_email or None,
        start_at=start.astimezone(UTC),
        end_at=(start + timedelta(minutes=duration_min)).astimezone(UTC),
        purpose=purpose,
        created_at=now.astimezone(UTC),
    )
    db.add(pb)
    _set_outcome(db, call_id, "pending")
    db.commit()
    return BookingResult(True, "pending", pending_id=pb.id)


def _claim(db, pending_id: int, from_status: str, to_status: str) -> bool:
    """Atomically move a row between statuses; False if someone else got there first."""
    n = (
        db.query(PendingBooking)
        .filter(PendingBooking.id == pending_id, PendingBooking.status == from_status)
        .update({"status": to_status}, synchronize_session=False)
    )
    db.commit()
    return n == 1


def approve_pending(db, cal: CalendarPort, pending_id: int, now: datetime) -> ApproveResult:
    pb = db.get(PendingBooking, pending_id)
    if pb is None:
        return "already_decided"
    db.refresh(pb)
    if pb.status == "pending" and _aware(pb.created_at) < _expiry_cutoff(now):
        if _claim(db, pending_id, "pending", "expired"):
            pb = db.get(PendingBooking, pending_id)
            pb.decided_at = now
            db.commit()
        return "expired"
    if pb.status == "expired":
        return "expired"
    if not _claim(db, pending_id, "pending", "approving"):
        return "already_decided"
    db.refresh(pb)
    start, end = _aware(pb.start_at), _aware(pb.end_at)
    duration = int((end - start).total_seconds() // 60)
    try:
        _lock(db)
        if not _check_free(db, cal, start, duration, now, exclude_id=pb.id):
            db.rollback()
            _claim(db, pending_id, "approving", "pending")
            return "slot_taken"
        event = cal.create_event(
            f"{pb.purpose} — {pb.caller_name}",
            start,
            end,
            f"Requested by {pb.caller_name} on a call; approved by you.",
            pb.caller_email,
        )
    except Exception as exc:
        db.rollback()
        _claim(db, pending_id, "approving", "pending")
        if isinstance(exc, CalendarUnavailable):
            return "calendar_unavailable"
        raise
    pb.status, pb.event_id, pb.decided_at = "approved", event.get("id"), now
    db.commit()
    return "approved"


def decline_pending(db, pending_id: int, now: datetime) -> Literal["declined", "already_decided"]:
    pb = db.get(PendingBooking, pending_id)
    if pb is None or pb.status != "pending":
        return "already_decided"
    pb.status, pb.decided_at = "declined", now
    db.commit()
    return "declined"
