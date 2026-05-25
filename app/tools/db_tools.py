"""
db_tools.py
LangChain @tools for transactional hospital data:
  - check_availability: list open slots for a specialty
  - book_appointment:   book a specific slot by ID
"""

import logging
from datetime import datetime

from langchain_core.tools import tool

from app.db.database import SessionLocal
from app.db.models import AppointmentSlot, Doctor

logger = logging.getLogger(__name__)


@tool
def check_availability(specialty: str) -> str:
    """
    Check available appointment slots for a given medical specialty.
    Use this when a patient asks about appointment availability or wants to
    know when they can see a doctor.

    Args:
        specialty: The medical specialty to check (e.g., 'Cardiology', 'Orthopedics').

    Returns:
        A formatted list of available slots with their IDs, or a message if none found.
    """
    db = SessionLocal()
    try:
        slots = (
            db.query(AppointmentSlot)
            .join(Doctor)
            .filter(
                Doctor.specialty.ilike(f"%{specialty}%"),
                AppointmentSlot.is_booked == False,
                AppointmentSlot.slot_datetime >= datetime.now(),
            )
            .order_by(AppointmentSlot.slot_datetime)
            .limit(5)
            .all()
        )

        if not slots:
            return f"No available slots found for {specialty}. Please try a different specialty or date."

        lines = [f"Available slots for {specialty}:"]
        for slot in slots:
            dt_str = slot.slot_datetime.strftime("%A, %B %d at %I:%M %p")
            lines.append(f"  • Slot ID {slot.id}: Dr. {slot.doctor.name} — {dt_str}")

        return "\n".join(lines)
    finally:
        db.close()


@tool
def book_appointment(slot_id: int, patient_name: str) -> str:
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
    db = SessionLocal()
    try:
        slot = db.query(AppointmentSlot).filter(AppointmentSlot.id == slot_id).first()

        if not slot:
            return f"Slot ID {slot_id} does not exist."

        if slot.is_booked:
            return f"Slot ID {slot_id} is already booked. Please choose another slot."

        slot.is_booked = True
        slot.patient_name = patient_name
        db.commit()
        db.refresh(slot)

        dt_str = slot.slot_datetime.strftime("%A, %B %d at %I:%M %p")
        return (
            f"✅ Appointment confirmed!\n"
            f"  Patient: {patient_name}\n"
            f"  Doctor: Dr. {slot.doctor.name} ({slot.doctor.specialty})\n"
            f"  Time: {dt_str}\n"
            f"  Booking ID: {slot.id}"
        )
    finally:
        db.close()
