import asyncio
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, HumanMessage

from app.db.models import Call, Contact
from app.services import calls


def test_start_call_idempotent(db):
    a, role, _ = calls.start_call(db, "CA1", "9876543210")
    b, _, _ = calls.start_call(db, "CA1", "9876543210")
    assert a.id == b.id
    assert db.query(Call).count() == 1
    assert role == "unknown"
    assert a.from_e164 == "+919876543210"


def test_start_call_known_contact(db):
    c = Contact(name="Riya", phone_e164="+919876543210", auto_book=True)
    db.add(c)
    db.commit()
    call, role, contact = calls.start_call(db, "CA2", "+91 98765 43210")
    assert role == "known" and call.role == "known"
    assert call.contact_id == c.id and contact.name == "Riya"


def test_end_call_sets_summary_and_notifies(db):
    call, _, _ = calls.start_call(db, "CA3", None)
    msgs = [HumanMessage("Hi, I'm Asha, can we do a call Tuesday?"), AIMessage("Requested Tuesday 3 PM.")]
    with (
        patch.object(calls, "summarize_transcript", AsyncMock(return_value="Asha asked for Tuesday.")),
        patch.object(calls, "notify_call_summary") as notify,
    ):
        out = asyncio.run(calls.end_call(db, call.id, msgs))
    assert out.summary == "Asha asked for Tuesday."
    assert out.ended_at is not None
    notify.assert_called_once_with(call.id)


def test_empty_transcript_no_llm():
    with patch.object(calls, "_summary_llm") as llm:
        assert asyncio.run(calls.summarize_transcript([])) == "No conversation."
    llm.ainvoke.assert_not_called()
