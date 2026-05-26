from datetime import datetime

from datetime import datetime, timedelta, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.db.database import Base


class Doctor(Base):
    __tablename__ = "doctors"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    specialty = Column(String, nullable=False, index=True)

    slots = relationship("AppointmentSlot", back_populates="doctor")


class AppointmentSlot(Base):
    __tablename__ = "appointment_slots"
    __table_args__ = (
        UniqueConstraint("doctor_id", "slot_datetime", name="uq_doctor_slot_time"),
    )

    id = Column(Integer, primary_key=True, index=True)
    doctor_id = Column(Integer, ForeignKey("doctors.id"), nullable=False, index=True)
    slot_datetime = Column(DateTime(timezone=True), nullable=False, index=True)
    is_booked = Column(Boolean, default=False, nullable=False, index=True)
    patient_name = Column(String, nullable=True)

    doctor = relationship("Doctor", back_populates="slots")


class Patient(Base):
    __tablename__ = "patients"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    dob = Column(String, nullable=True)  # ISO date string: "YYYY-MM-DD"


class SlotReservation(Base):
    """
    Soft-hold on a slot for a single user while they're confirming a booking.
    Expires after RESERVATION_TTL_SECONDS. Cleared on book_appointment.
    """
    __tablename__ = "slot_reservations"
    __table_args__ = (
        UniqueConstraint("slot_id", name="uq_reservation_slot"),
    )

    id = Column(Integer, primary_key=True, index=True)
    slot_id = Column(Integer, ForeignKey("appointment_slots.id"), nullable=False, index=True)
    user_id = Column(String, nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)

    slot = relationship("AppointmentSlot")


RESERVATION_TTL_SECONDS = 90


def reservation_expiry_now() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=RESERVATION_TTL_SECONDS)
