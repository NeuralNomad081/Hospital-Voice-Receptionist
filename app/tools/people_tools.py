"""
people_tools.py
Owner-only tools for the people they know: look someone up, save a new contact, keep notes.

Notes are private to the owner. No caller tool and no caller prompt reads them.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.tools import tool
from sqlalchemy import func, or_

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import Contact
from app.services.callers import normalize_phone

MAX_NOTES = 4000
MAX_NOTE = 1000  # one note


def _keep_recent(notes: str) -> tuple[str, int]:
    """Drop the oldest notes (one per line) until they fit; return them and how many went."""
    lines = notes.split("\n")
    dropped = 0
    while len("\n".join(lines)) > MAX_NOTES and len(lines) > 1:
        lines.pop(0)
        dropped += 1
    return "\n".join(lines)[-MAX_NOTES:], dropped


def _describe(c: Contact) -> str:
    parts = [f"{c.name}, {c.phone_e164}"]
    if c.email:
        parts.append(c.email)
    parts.append("can book directly" if c.auto_book else "bookings need your approval")
    line = " · ".join(parts)
    return line + (f"\nNotes:\n{c.notes}" if c.notes else "")


def _find(db, who: str) -> list[Contact]:
    who = who.strip()
    phone = normalize_phone(who)
    if phone:
        exact = db.query(Contact).filter(Contact.phone_e164 == phone).all()
        if exact:
            return exact
    like = f"%{who.lower()}%"
    return (
        db.query(Contact)
        .filter(or_(func.lower(Contact.name).like(like), func.lower(Contact.email).like(like)))
        .order_by(Contact.name)
        .limit(5)
        .all()
    )


@tool
def find_contact(who: str) -> str:
    """Look up one of the owner's contacts by name, phone or email, with the notes kept on them."""
    db = SessionLocal()
    try:
        found = _find(db, who)
        if not found:
            return f"No contact matches {who!r}."
        return "\n\n".join(_describe(c) for c in found)
    finally:
        db.close()


@tool
def add_contact(name: str, phone: str, email: str = "", note: str = "") -> str:
    """Save a new contact. They can't book directly until the owner turns that on in Contacts."""
    number = normalize_phone(phone)
    if number is None:
        return "That phone number isn't valid."
    if not name.strip():
        return "I need a name for the contact."
    db = SessionLocal()
    try:
        if db.query(Contact).filter(Contact.phone_e164 == number).one_or_none():
            return "A contact with that number already exists. Use add_note to add to it."
        db.add(
            Contact(
                name=name.strip()[:120],
                phone_e164=number,
                email=email.strip() or None,
                notes=_stamp(note[:MAX_NOTE]) if note.strip() else None,
            )
        )
        db.commit()
        return f"Saved {name.strip()}."
    finally:
        db.close()


def _stamp(note: str) -> str:
    day = datetime.now(ZoneInfo(settings.owner_timezone)).strftime("%d %b %Y")
    # One note per line: line breaks inside a note become spaces, so trimming old notes
    # removes whole notes and the dropped count is a count of notes.
    return f"{day}: {' '.join(note.split())}"


@tool
def add_note(who: str, note: str) -> str:
    """Add a dated note about a contact (found by name, phone or email), e.g. what was discussed."""
    if not note.strip():
        return "There's nothing to note."
    db = SessionLocal()
    try:
        found = _find(db, who)
        if not found:
            return f"No contact matches {who!r}. Save them with add_contact first."
        if len(found) > 1:
            return "More than one contact matches: " + ", ".join(c.name for c in found) + ". Which one?"
        # Lock the row while appending, so two notes added at once can't overwrite each
        # other (Postgres; SQLite serialises writes anyway).
        c = db.query(Contact).filter(Contact.id == found[0].id).with_for_update().one()
        entry = _stamp(note[:MAX_NOTE])
        c.notes, dropped = _keep_recent(f"{c.notes}\n{entry}" if c.notes else entry)
        db.commit()
        if dropped:
            return f"Noted on {c.name}. Their notes were full, so the {dropped} oldest note(s) were removed."
        return f"Noted on {c.name}."
    finally:
        db.close()


PEOPLE_TOOLS = [find_contact, add_contact, add_note]
