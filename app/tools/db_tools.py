"""
db_tools.py
LangChain @tools for transactional hospital data:
  - check_availability: list open slots for a specialty (creates short-lived reservations)
  - book_appointment:   book a specific slot by ID (consumes a valid reservation)

Slot reservation flow
---------------------
When `check_availability` surfaces a slot to the user, it inserts a row into
`slot_reservations` (or refreshes the user's existing row) with an expiry
~90 s in the future. A slot is considered "available" only when:
  - it is not booked, AND
  - it has no live reservation by any *other* user.

`book_appointment` succeeds only when the slot is reserved by the same
user_id (or is free, as a fallback). This closes the check→book race
window without long-lived locks.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from zoneinfo import ZoneInfo

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import AppointmentSlot, Doctor, SlotReservation, reservation_expiry_now
from app.services.calendar_service import list_upcoming_events

logger = logging.getLogger(__name__)


def _purge_expired_reservations(db) -> None:
    """Bulk-delete expired reservations. Cheap; runs on each availability check."""
    now = datetime.now(timezone.utc)
    db.query(SlotReservation).filter(SlotReservation.expires_at < now).delete(synchronize_session=False)


def _reserve(db, slot: AppointmentSlot, user_id: str) -> SlotReservation:
    """Upsert a reservation for (slot, user). One row per slot via unique constraint."""
    res = db.query(SlotReservation).filter(SlotReservation.slot_id == slot.id).first()
    if res is None:
        res = SlotReservation(slot_id=slot.id, user_id=user_id, expires_at=reservation_expiry_now())
        db.add(res)
    else:
        # Same user — refresh; different user — leave alone (caller checks).
        if res.user_id == user_id:
            res.expires_at = reservation_expiry_now()
    return res


@tool
def check_availability(specialty: str, config: RunnableConfig) -> str:
    """
    Check available appointment slots for a given medical specialty.

    Args:
        specialty: The medical specialty to check (e.g., 'Cardiology').

    Returns:
        A formatted list of available slots with their IDs, or a message if none found.
    """
    user_id = config.get("configurable", {}).get("patient_id", "") or ""
    db = SessionLocal()
    try:
        _purge_expired_reservations(db)

        safe_specialty = specialty.replace("%", "").replace("_", "")
        doctors = (
            db.query(Doctor)
            .filter(Doctor.specialty.ilike(f"%{safe_specialty}%"))
            .all()
        )
        if not doctors:
            return f"No doctors found for specialty: {specialty}."

        tz = ZoneInfo(settings.hospital_timezone)
        now = datetime.now(tz)

        try:
            events = list_upcoming_events(days_ahead=7)
        except Exception as exc:
            logger.warning("Calendar unavailable, falling back to DB-only: %s", exc)
            events = []

        # Map doctor_id → list of (start, end) busy windows from calendar.
        # Prefer extendedProperties.private.doctor_id; fall back to name substring for
        # legacy events created before the migration.
        busy: dict[int, list[tuple[datetime, datetime]]] = {d.id: [] for d in doctors}
        for ev in events:
            from app.tools.calendar_tools import _parse_datetime  # local to avoid circular import at module load
            start_s = ev.get("start", {}).get("dateTime")
            end_s = ev.get("end", {}).get("dateTime")
            if not start_s or not end_s:
                continue
            try:
                ev_start = _parse_datetime(start_s)
                ev_end = _parse_datetime(end_s)
            except ValueError:
                continue
            props = (ev.get("extendedProperties") or {}).get("private") or {}
            ev_doc_id_raw = props.get("doctor_id")
            ev_doc_id: int | None = None
            if ev_doc_id_raw is not None:
                try:
                    ev_doc_id = int(ev_doc_id_raw)
                except (TypeError, ValueError):
                    ev_doc_id = None

            if ev_doc_id is not None and ev_doc_id in busy:
                busy[ev_doc_id].append((ev_start, ev_end))
                continue

            summary = ev.get("summary", "") or ""
            for doc in doctors:
                if doc.name and doc.name in summary:
                    busy[doc.id].append((ev_start, ev_end))

        doctor_ids = [d.id for d in doctors]
        existing_rows = (
            db.query(AppointmentSlot)
            .filter(
                AppointmentSlot.doctor_id.in_(doctor_ids),
                AppointmentSlot.slot_datetime >= now,
                AppointmentSlot.slot_datetime <= now + timedelta(days=8),
            )
            .all()
        )
        existing_by_key: dict[tuple[int, datetime], AppointmentSlot] = {
            (r.doctor_id, r.slot_datetime): r for r in existing_rows
        }

        # Live reservations held by *other* users (current user's own holds don't block).
        held_slot_ids: set[int] = set(
            r.slot_id for r in (
                db.query(SlotReservation)
                .filter(
                    SlotReservation.expires_at > datetime.now(timezone.utc),
                    SlotReservation.user_id != user_id,
                )
                .all()
            )
        )

        rendered: list[tuple[AppointmentSlot, str]] = []

        for day_offset in range(7):
            day = now + timedelta(days=day_offset)
            if day.weekday() >= 5:
                continue
            slots_for_day = 0
            for hour in range(9, 17):
                if slots_for_day >= 5:
                    break
                for minute in (0, 30):
                    if slots_for_day >= 5:
                        break
                    slot_start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
                    if slot_start <= now:
                        continue
                    slot_end = slot_start + timedelta(minutes=30)
                    slot_start_utc = slot_start.astimezone(ZoneInfo("UTC"))
                    slot_end_utc = slot_end.astimezone(ZoneInfo("UTC"))

                    for doctor in doctors:
                        is_busy = any(
                            slot_start_utc < ev_end and slot_end_utc > ev_start
                            for ev_start, ev_end in busy.get(doctor.id, [])
                        )
                        if is_busy:
                            continue

                        key = (doctor.id, slot_start)
                        existing_slot = existing_by_key.get(key)
                        if existing_slot and existing_slot.is_booked:
                            continue
                        if existing_slot and existing_slot.id in held_slot_ids:
                            continue
                        if not existing_slot:
                            existing_slot = AppointmentSlot(
                                doctor_id=doctor.id,
                                slot_datetime=slot_start,
                                is_booked=False,
                            )
                            db.add(existing_slot)
                            existing_by_key[key] = existing_slot

                        dt_str = slot_start.strftime("%A, %B %d at %I:%M %p")
                        rendered.append((existing_slot, f"  • Slot ID {{}}: Dr. {doctor.name} — {dt_str}"))
                        slots_for_day += 1
                        break

        if rendered:
            db.flush()  # assign IDs to new slots
            for slot, _ in rendered:
                if user_id:
                    _reserve(db, slot, user_id)

        if not rendered:
            db.commit()
            return f"No available slots found for {specialty}. Please try a different specialty or date."

        out = [tpl.format(slot.id) for slot, tpl in rendered]
        db.commit()

        ttl_note = ""
        if user_id:
            ttl_note = (
                "\n\n(Slots above are held for you for ~90 seconds — please confirm "
                "your choice promptly so we can finalise the booking.)"
            )
        return "\n".join([f"Available slots for {specialty}:"] + out) + ttl_note

    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@tool
def book_appointment(slot_id: int, patient_name: str, config: RunnableConfig) -> str:
    """
    Book a specific appointment slot for a patient.
    Only call this after confirming the patient's name and the desired slot ID
    via check_availability.

    Args:
        slot_id:      The numeric ID of the slot to book (from check_availability).
        patient_name: The full name of the patient.

    Returns:
        A confirmation message with booking details, or an error if the slot is unavailable.
    """
    user_id = config.get("configurable", {}).get("patient_id", "") or ""
    db = SessionLocal()
    try:
        _purge_expired_reservations(db)

        slot = (
            db.query(AppointmentSlot)
            .filter(AppointmentSlot.id == slot_id)
            .with_for_update()
            .first()
        )
        if not slot:
            return f"Slot ID {slot_id} does not exist."
        if slot.is_booked:
            return f"Slot ID {slot_id} is already booked. Please choose another slot."

        # Reservation guard: if held by someone else, refuse.
        res = db.query(SlotReservation).filter(SlotReservation.slot_id == slot_id).first()
        if res and res.user_id != user_id and res.expires_at > datetime.now(timezone.utc):
            return f"Slot ID {slot_id} is being held by another patient — please pick a different slot."

        slot.is_booked = True
        slot.patient_name = patient_name
        if res:
            db.delete(res)
        db.commit()
        db.refresh(slot)

        dt_str = slot.slot_datetime.strftime("%A, %B %d at %I:%M %p")
        return (
            f"✅ Appointment confirmed!\n"
            f"  Patient: {patient_name}\n"
            f"  Doctor: Dr. {slot.doctor.name} ({slot.doctor.specialty})\n"
            f"  Specialty: {slot.doctor.specialty}\n"
            f"  Doctor ID: {slot.doctor.id}\n"
            f"  Time: {dt_str}\n"
            f"  Booking ID: {slot.id}"
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
