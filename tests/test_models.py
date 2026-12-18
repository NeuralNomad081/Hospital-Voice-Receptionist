import pytest
from sqlalchemy.exc import IntegrityError

from app.db.models import Contact, get_owner_settings


def test_get_owner_settings_creates_defaults(db):
    s = get_owner_settings(db)
    assert s.id == 1
    assert s.timezone == "Asia/Kolkata"
    assert s.work_start == "10:00"
    assert s.work_end == "19:00"
    assert s.work_days == "0,1,2,3,4"
    assert s.default_duration_min == 30
    assert s.buffer_min == 15
    assert s.max_per_day == 5
    assert s.google_refresh_token_enc is None
    again = get_owner_settings(db)
    assert again.id == 1


def test_contact_phone_unique(db):
    db.add(Contact(name="A", phone_e164="+919876543210"))
    db.commit()
    db.add(Contact(name="B", phone_e164="+919876543210"))
    with pytest.raises(IntegrityError):
        db.commit()
