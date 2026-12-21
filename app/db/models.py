"""
models.py
Personal-assistant data model (single owner).

  owner_settings   : one row (id=1) — Google token, timezone, scheduling prefs
  contacts         : people the owner knows; `auto_book` grants direct booking
  calls            : one row per phone call the assistant answered
  pending_bookings : slots unknown callers asked for, awaiting owner approval
  tasks            : the owner's to-dos; one with remind_at is also a reminder
"""

from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text

from app.db.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class OwnerSettings(Base):
    __tablename__ = "owner_settings"

    id = Column(Integer, primary_key=True)
    google_refresh_token_enc = Column(Text, nullable=True)
    timezone = Column(String, nullable=False, default="Asia/Kolkata")
    work_days = Column(String, nullable=False, default="0,1,2,3,4")  # 0 = Monday
    work_start = Column(String, nullable=False, default="10:00")
    work_end = Column(String, nullable=False, default="19:00")
    default_duration_min = Column(Integer, nullable=False, default=30)
    buffer_min = Column(Integer, nullable=False, default=15)
    max_per_day = Column(Integer, nullable=False, default=5)
    calendar_down_alerted_at = Column(DateTime(timezone=True), nullable=True)
    # Daily briefing on Telegram at this local time ("HH:MM"); empty turns it off.
    briefing_time = Column(String, nullable=False, default="08:00")
    briefing_sent_on = Column(String, nullable=True)  # local date (ISO) of the last briefing
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class Contact(Base):
    __tablename__ = "contacts"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    phone_e164 = Column(String, nullable=False, unique=True, index=True)
    email = Column(String, nullable=True)
    auto_book = Column(Boolean, nullable=False, default=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class Call(Base):
    __tablename__ = "calls"

    id = Column(Integer, primary_key=True)
    provider_call_id = Column(String, nullable=False, unique=True, index=True)
    from_e164 = Column(String, nullable=True)
    role = Column(String, nullable=False, default="unknown")  # owner | known | unknown
    contact_id = Column(Integer, ForeignKey("contacts.id", ondelete="SET NULL"), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    summary = Column(Text, nullable=True)
    outcome = Column(String, nullable=False, default="no_action")  # booked | pending | message | no_action
    message = Column(Text, nullable=True)
    callback_requested = Column(Boolean, nullable=False, default=False)


class PendingBooking(Base):
    __tablename__ = "pending_bookings"

    id = Column(Integer, primary_key=True)
    call_id = Column(Integer, ForeignKey("calls.id", ondelete="SET NULL"), nullable=True)
    caller_name = Column(String, nullable=False)
    caller_e164 = Column(String, nullable=True)
    caller_email = Column(String, nullable=True)
    start_at = Column(DateTime(timezone=True), nullable=False)
    end_at = Column(DateTime(timezone=True), nullable=False)
    purpose = Column(Text, nullable=False)
    status = Column(
        String, nullable=False, default="pending", index=True
    )  # pending | approving | approved | declined | expired
    event_id = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    decided_at = Column(DateTime(timezone=True), nullable=True)


class Task(Base):
    __tablename__ = "tasks"

    id = Column(Integer, primary_key=True)
    text = Column(Text, nullable=False)
    remind_at = Column(DateTime(timezone=True), nullable=True, index=True)
    reminded_at = Column(DateTime(timezone=True), nullable=True)
    done_at = Column(DateTime(timezone=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


def get_owner_settings(db) -> OwnerSettings:
    """Return the single settings row, creating it with defaults if absent."""
    row = db.get(OwnerSettings, 1)
    if row is None:
        row = OwnerSettings(id=1)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row
