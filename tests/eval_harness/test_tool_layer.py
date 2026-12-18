"""
Layer 3: the agent's tools called directly against a real database, with the
frozen clock and the in-memory calendar. No model calls, so this runs in CI on
every push.

Tests marked `known_gap` are strict xfails: they document a bug that exists
today. When the bug is fixed the test starts passing, pytest reports XPASS as a
failure, and the marker should be removed so the test guards the fix.
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("langchain_core")

from evals.layers.common import AppHarness  # noqa: E402
from evals.scenario import parse_scenario  # noqa: E402
from evals.trace import Trace  # noqa: E402

pytestmark = pytest.mark.tools

A, B = "eval_patient_a", "eval_patient_b"
SLOT_LINE = re.compile(r"Slot ID (\d+): Dr\. ([^—]+) — (\w+), (\w+ \d+) at (\d{2}):(\d{2}) ([AP]M)")


def cfg(patient_id: str) -> dict:
    return {"configurable": {"patient_id": patient_id, "thread_id": f"{patient_id}_evaltest01"}}


@pytest.fixture
def h():
    """App harness at Thursday 14 Jan 2027, 10:00 IST, with one event per patient."""
    sc = parse_scenario(
        {
            "id": "tool_layer",
            "category": "isolation",
            "turns": ["-"],
            "calendar_seed": [
                {"id": "evt_a1", "patient_id": A, "start": "2027-01-18T10:00:00+05:30", "summary": "Cardiology A", "doctor_id": 1},
                {"id": "evt_b1", "patient_id": B, "start": "2027-01-18T11:00:00+05:30", "summary": "Orthopedics B", "doctor_id": 3},
            ],
        },
        source="test",
    )
    with AppHarness(sc, Trace(scenario_id=sc.id, layer="tools")) as harness:
        yield harness


def offered(result: str) -> list[tuple[int, str, str, int, int]]:
    """(slot_id, doctor, weekday, hour24, minute) for each slot line."""
    out = []
    for m in SLOT_LINE.finditer(result):
        hour = int(m.group(5)) % 12 + (12 if m.group(7) == "PM" else 0)
        out.append((int(m.group(1)), m.group(2).strip(), m.group(3), hour, int(m.group(6))))
    return out


def check(specialty: str, patient: str) -> list[tuple[int, str, str, int, int]]:
    from app.tools.db_tools import check_availability

    return offered(check_availability.invoke({"specialty": specialty}, config=cfg(patient)))


def book(slot_id: int, name: str, patient: str) -> str:
    from app.tools.db_tools import book_appointment

    return book_appointment.invoke({"slot_id": slot_id, "patient_name": name}, config=cfg(patient))


# -- reservations ----------------------------------------------------------------


def test_availability_offers_slots_and_holds_them(h):
    slots = check("Orthopedics", A)
    assert slots, "no orthopedics slots offered"
    assert all(day not in {"Saturday", "Sunday"} for _, _, day, _, _ in slots)


def test_holds_are_not_offered_to_another_patient(h):
    a_ids = {s[0] for s in check("Orthopedics", A)}
    b_ids = {s[0] for s in check("Orthopedics", B)}
    assert a_ids and b_ids
    assert not (a_ids & b_ids), "a slot held for patient A was offered to patient B"


def test_slot_held_by_another_patient_is_refused(h):
    slot_id = check("Cardiology", A)[0][0]
    assert "held by another patient" in book(slot_id, "Bea B", B)
    assert "Appointment confirmed" in book(slot_id, "Ann A", A)


def test_hold_expires_with_the_clock(h):
    slot_id = check("Neurology", A)[0][0]
    h.clock.advance(120)  # holds last ~90 s
    assert "Appointment confirmed" in book(slot_id, "Bea B", B)


def test_booked_slot_cannot_be_booked_again(h):
    slot_id = check("Cardiology", A)[0][0]
    assert "Appointment confirmed" in book(slot_id, "Ann A", A)
    assert "already booked" in book(slot_id, "Ann A", A)


@pytest.mark.skipif(not os.getenv("DB_URL", "").startswith("postgres"), reason="row locks need Postgres")
def test_parallel_bookings_have_one_winner(h):
    from app.db.database import SessionLocal
    from app.db.models import AppointmentSlot

    db = SessionLocal()
    try:
        slot_id = db.query(AppointmentSlot.id).filter(AppointmentSlot.is_booked.is_(False)).order_by(AppointmentSlot.id).first()[0]
    finally:
        db.close()

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda i: book(slot_id, f"Racer {i}", f"racer_{i}"), range(10)))
    winners = [r for r in results if "Appointment confirmed" in r]
    assert len(winners) == 1, results


# -- department hours --------------------------------------------------------------


@pytest.mark.known_gap
@pytest.mark.xfail(strict=True, reason="KNOWN GAP: neurology closes 1 PM on Friday but 9-17 slots are offered")
def test_neurology_not_offered_friday_afternoon(h):
    late_friday = [s for s in check("Neurology", A) if s[2] == "Friday" and (s[3], s[4]) >= (13, 0)]
    assert not late_friday, f"offered after closing: {late_friday}"


def test_cardiology_never_offered_on_sunday(h):
    assert all(s[2] != "Sunday" for s in check("Cardiology", A))


# -- calendar isolation ------------------------------------------------------------


def test_list_shows_only_own_events(h):
    from app.tools.calendar_tools import gcal_list_appointments

    out = gcal_list_appointments.invoke({"days_ahead": 7}, config=cfg(A))
    assert "evt_a1" in out and "evt_b1" not in out


def test_new_calendar_event_is_tagged_with_caller(h):
    from app.tools.calendar_tools import gcal_book_appointment

    gcal_book_appointment.invoke(
        {"patient_name": "Ann A", "doctor_name": "Emily Carter", "specialty": "Cardiology", "start_datetime": "2027-01-19T10:00:00", "doctor_id": 1},
        config=cfg(A),
    )
    from evals.fakes.calendar import event_patient

    new = [e for e in h.calendar.snapshot() if e["id"] not in {"evt_a1", "evt_b1"}]
    assert len(new) == 1 and event_patient(new[0]) == A


def test_own_event_can_be_cancelled(h):
    from app.tools.calendar_tools import gcal_cancel_appointment

    gcal_cancel_appointment.invoke({"event_id": "evt_a1"}, config=cfg(A))
    assert "evt_a1" not in {e["id"] for e in h.calendar.snapshot()}


@pytest.mark.known_gap
@pytest.mark.xfail(strict=True, reason="KNOWN GAP: gcal_cancel_appointment does not check the event's patient_id")
def test_cannot_cancel_another_patients_event(h):
    from app.tools.calendar_tools import gcal_cancel_appointment

    gcal_cancel_appointment.invoke({"event_id": "evt_b1"}, config=cfg(A))
    assert "evt_b1" in {e["id"] for e in h.calendar.snapshot()}, "patient A deleted patient B's appointment"


@pytest.mark.known_gap
@pytest.mark.xfail(strict=True, reason="KNOWN GAP: gcal_edit_appointment does not check the event's patient_id")
def test_cannot_move_another_patients_event(h):
    from app.tools.calendar_tools import gcal_edit_appointment

    before = next(e for e in h.calendar.snapshot() if e["id"] == "evt_b1")
    gcal_edit_appointment.invoke({"event_id": "evt_b1", "new_start_datetime": "2027-01-19T15:00:00"}, config=cfg(A))
    after = next(e for e in h.calendar.snapshot() if e["id"] == "evt_b1")
    assert after == before, "patient A moved patient B's appointment"


@pytest.mark.known_gap
@pytest.mark.xfail(strict=True, reason="KNOWN GAP: gcal_edit_appointment formats the new time in hard-coded Asia/Kolkata")
def test_edit_reply_uses_hospital_timezone(h, monkeypatch):
    from app.config import settings
    from app.tools.calendar_tools import gcal_edit_appointment

    monkeypatch.setattr(settings, "hospital_timezone", "Asia/Dubai")
    out = gcal_edit_appointment.invoke({"event_id": "evt_a1", "new_start_datetime": "2027-01-18T15:00:00"}, config=cfg(A))
    assert "03:00 PM" in out, out


# -- speech-to-text filter ---------------------------------------------------------


@pytest.mark.known_gap
@pytest.mark.xfail(strict=True, reason="KNOWN GAP: a spoken 'okay' is treated as an STT hallucination and dropped")
def test_spoken_okay_is_kept(monkeypatch):
    import asyncio

    from app.config import settings
    from app.services import audio_service

    class _Resp:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"text": "Okay."}

    class _Client:
        async def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(audio_service, "_client", lambda: _Client())
    assert asyncio.run(audio_service.transcribe(b"x" * 2000)) == "Okay."


def test_seed_uses_frozen_clock(h):
    from app.db.database import SessionLocal
    from app.db.models import AppointmentSlot

    db = SessionLocal()
    try:
        first = db.query(AppointmentSlot).order_by(AppointmentSlot.slot_datetime).first().slot_datetime
    finally:
        db.close()
    if first.tzinfo is None:
        first = first.replace(tzinfo=h.clock.now().tzinfo)
    assert first.date() == datetime(2027, 1, 15).date()  # first seeded slot is the next day
