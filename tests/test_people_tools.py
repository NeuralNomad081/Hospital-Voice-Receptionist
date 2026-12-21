"""Owner-only contact tools, and notes staying away from callers."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.db.models import Contact
from app.graph.nodes import build_system_prompt
from app.tools import people_tools
from app.tools.assistant_tools import ROLE_TOOLS

SECRET_NOTE = "owes us 40k, be firm"


@pytest.fixture(autouse=True)
def _db(db, monkeypatch):
    monkeypatch.setattr(people_tools, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)


def test_tools_are_owner_only():
    names = {"find_contact", "add_contact", "add_note"}
    assert names <= {t.name for t in ROLE_TOOLS["owner"]}
    for role in ("known", "unknown"):
        assert not names & {t.name for t in ROLE_TOOLS[role]}


def test_add_find_and_note(db):
    assert (
        people_tools.add_contact.invoke({"name": "Meera Rao", "phone": "98111 22233", "note": "met at PyCon"})
        == "Saved Meera Rao."
    )
    assert "already exists" in people_tools.add_contact.invoke({"name": "M", "phone": "+919811122233"})
    assert people_tools.add_note.invoke({"who": "meera", "note": "prefers mornings"}) == "Noted on Meera Rao."
    out = people_tools.find_contact.invoke({"who": "+91 98111 22233"})
    assert "Meera Rao, +919811122233" in out
    assert "met at PyCon" in out and "prefers mornings" in out
    assert "bookings need your approval" in out


def test_ambiguous_note_asks_which(db):
    db.add_all(
        [
            Contact(name="Amit Shah", phone_e164="+919800000001"),
            Contact(name="Amit Jain", phone_e164="+919800000002"),
        ]
    )
    db.commit()
    assert "More than one" in people_tools.add_note.invoke({"who": "amit", "note": "x"})


def test_bad_phone_and_missing_contact():
    assert people_tools.add_contact.invoke({"name": "X", "phone": "12"}) == "That phone number isn't valid."
    assert "No contact matches" in people_tools.find_contact.invoke({"who": "nobody"})


@pytest.mark.parametrize("role", ["known", "unknown"])
def test_caller_prompts_never_carry_notes(db, role):
    db.add(Contact(name="Ravi", phone_e164="+919822222222", auto_book=True, notes=SECRET_NOTE))
    db.commit()
    prompt = build_system_prompt(role, "Ravi", datetime.now(ZoneInfo("Asia/Kolkata")))
    assert SECRET_NOTE not in prompt


def test_full_notes_drop_whole_old_lines_and_say_so(db):
    db.add(
        Contact(
            name="Long Notes",
            phone_e164="+919800000009",
            notes="\n".join(f"line {i} " + "x" * 90 for i in range(45)),
        )
    )
    db.commit()
    out = people_tools.add_note.invoke({"who": "Long Notes", "note": "newest"})
    assert "oldest note(s) were removed" in out
    notes = db.query(Contact).filter_by(name="Long Notes").one().notes
    assert len(notes) <= people_tools.MAX_NOTES
    assert notes.split("\n")[0].startswith("line ")  # cut at a line, not mid-line
    assert notes.endswith("newest")


def test_a_new_contacts_note_is_capped(db):
    people_tools.add_contact.invoke({"name": "Big", "phone": "+919800000010", "note": "y" * 9000})
    notes = db.query(Contact).filter_by(name="Big").one().notes
    assert notes.count("y") == people_tools.MAX_NOTE


def test_a_multi_line_note_is_kept_as_one_note(db):
    people_tools.add_contact.invoke({"name": "Multi", "phone": "+919800000011"})
    people_tools.add_note.invoke({"who": "Multi", "note": "Met at the bank.\nFollow up Friday."})
    notes = db.query(Contact).filter_by(name="Multi").one().notes
    assert "\n" not in notes and notes.endswith("Met at the bank. Follow up Friday.")


def test_full_notes_report_notes_dropped(db):
    db.add(
        Contact(name="Count Me", phone_e164="+919800000012", notes="\n".join("x" * 199 for _ in range(20)))
    )
    db.commit()
    out = people_tools.add_note.invoke({"who": "Count Me", "note": "z" * 300})
    assert "the 2 oldest note(s) were removed" in out
