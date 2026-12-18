import pytest

from app.config import settings
from app.db.models import Contact
from app.services.callers import classify_caller, normalize_phone

OWNER = "+919999900000"


@pytest.fixture(autouse=True)
def owner_phone(monkeypatch):
    monkeypatch.setattr(settings, "owner_phone", OWNER)
    monkeypatch.setattr(settings, "owner_caller_id_trusted", False)


@pytest.mark.parametrize("raw", ["+91 98765 43210", "09876543210", "9876543210", "+919876543210"])
def test_normalize_variants(raw):
    assert normalize_phone(raw) == "+919876543210"


@pytest.mark.parametrize("raw", [None, "", "anonymous", "private", "Unknown"])
def test_normalize_withheld(raw):
    assert normalize_phone(raw) is None


def test_owner_number_not_trusted_by_default(db):
    assert classify_caller(db, "09999900000") == ("unknown", None)


def test_owner_number_trusted(db, monkeypatch):
    monkeypatch.setattr(settings, "owner_caller_id_trusted", True)
    assert classify_caller(db, "09999900000") == ("owner", None)


def test_known_contact_auto_book(db):
    c = Contact(name="Riya", phone_e164="+919876543210", auto_book=True)
    db.add(c)
    db.commit()
    role, contact = classify_caller(db, "98765 43210")
    assert role == "known"
    assert contact.id == c.id


def test_contact_without_auto_book_is_unknown(db):
    c = Contact(name="Recruiter", phone_e164="+919876543210", auto_book=False)
    db.add(c)
    db.commit()
    role, contact = classify_caller(db, "+919876543210")
    assert role == "unknown"
    assert contact.id == c.id


def test_withheld_is_unknown(db):
    assert classify_caller(db, None) == ("unknown", None)
