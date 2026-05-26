"""
seed.py
Populates the database with sample doctors and appointment slots.
Called automatically at startup if the DB is empty.
"""

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import AppointmentSlot, Doctor, Patient

logger = logging.getLogger(__name__)

DOCTORS = [
    {"name": "Emily Carter", "specialty": "Cardiology"},
    {"name": "James Patel", "specialty": "Cardiology"},
    {"name": "Sarah Nguyen", "specialty": "Orthopedics"},
    {"name": "Michael Torres", "specialty": "Orthopedics"},
    {"name": "Linda Hoffman", "specialty": "Neurology"},
]


def seed_if_empty():
    """Inserts seed data only if the doctors table is empty."""
    db = SessionLocal()
    try:
        if db.query(Doctor).count() > 0:
            logger.info("DB already seeded, skipping.")
            return

        logger.info("Seeding database with sample doctors and slots...")

        tz = ZoneInfo(settings.hospital_timezone)
        now = datetime.now(tz).replace(minute=0, second=0, microsecond=0)

        for doc_data in DOCTORS:
            doctor = Doctor(**doc_data)
            db.add(doctor)
            db.flush()  # get doctor.id before committing

            # Create 20 slots spread over the next 10 working days
            slot_count = 0
            day_offset = 1
            while slot_count < 20:
                candidate = now + timedelta(days=day_offset)
                # Skip weekends
                if candidate.weekday() < 5:
                    for hour in [9, 10, 11, 14, 15]:
                        if slot_count >= 20:
                            break
                        slot_dt = candidate.replace(hour=hour)
                        db.add(AppointmentSlot(doctor_id=doctor.id, slot_datetime=slot_dt))
                        slot_count += 1
                day_offset += 1

        db.commit()
        logger.info("Database seeded successfully.")
    except Exception:
        db.rollback()
        logger.exception("Failed to seed database.")
    finally:
        db.close()
