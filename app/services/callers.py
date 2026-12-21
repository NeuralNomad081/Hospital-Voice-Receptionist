"""
callers.py
Phone-number normalisation and caller classification.

Roles:
  owner   — only when OWNER_CALLER_ID_TRUSTED is on and the number is the owner's.
            Off by default: forwarded calls may carry the owner's own number.
  known   — a saved contact with auto_book enabled.
  unknown — everyone else (a saved contact without auto_book is still "unknown",
            but the contact is returned so the agent can greet them by name).
"""

from typing import Literal

import phonenumbers

from app.config import settings
from app.db.models import Contact

CallerRole = Literal["owner", "known", "unknown"]


def normalize_phone(raw: str | None, default_region: str = "IN") -> str | None:
    """Return E.164 form, or None for empty, withheld or unparseable numbers."""
    if not raw or not raw.strip():
        return None
    try:
        parsed = phonenumbers.parse(raw.strip(), default_region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(parsed):
        return None
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def classify_caller(db, from_raw: str | None) -> tuple[CallerRole, Contact | None]:
    number = normalize_phone(from_raw)
    if number is None:
        return "unknown", None
    if settings.owner_caller_id_trusted and number == normalize_phone(settings.owner_phone):
        return "owner", None
    contact = db.query(Contact).filter(Contact.phone_e164 == number).one_or_none()
    if contact is not None and contact.auto_book:
        return "known", contact
    return "unknown", contact
