"""Owner-only tools: recent calls and pending requests."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from app.db.models import Call, PendingBooking
from app.tools import owner_tools
from app.tools.assistant_tools import ROLE_TOOLS


@pytest.fixture(autouse=True)
def _db(db, monkeypatch):
    monkeypatch.setattr(owner_tools, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)


def _names(role):
    return {t.name for t in ROLE_TOOLS[role]}


def test_only_the_owner_gets_these_tools():
    names = {"recent_calls", "pending_requests", "decide_request"}
    assert names <= _names("owner")
    assert not names & (_names("known") | _names("unknown"))


def test_recent_calls_lists_messages(db):
    now = datetime.now(UTC)
    db.add(
        Call(
            provider_call_id="c1",
            from_e164="+919811111111",
            started_at=now - timedelta(hours=1),
            outcome="message_taken",
            message="Call me about the invoice",
            callback_requested=True,
        )
    )
    db.add(
        Call(
            provider_call_id="c2",
            from_e164="+919822222222",
            started_at=now - timedelta(days=9),
            outcome="message_taken",
            message="old",
        )
    )
    db.commit()
    out = owner_tools.recent_calls.invoke({"days": 2})
    assert "Call me about the invoice" in out and "call back" in out
    assert "old" not in out


def _pending(db, **kw):
    now = datetime.now(UTC)
    pb = PendingBooking(
        caller_name="Ravi",
        caller_e164="+919833333333",
        purpose="Interview",
        start_at=now + timedelta(days=1),
        end_at=now + timedelta(days=1, minutes=30),
        created_at=now,
        status="pending",
        **kw,
    )
    db.add(pb)
    db.commit()
    return pb


def test_pending_requests_and_decline(db):
    pb = _pending(db)
    assert f"Request {pb.id}: Ravi, Interview" in owner_tools.pending_requests.invoke({})
    assert owner_tools.decide_request.invoke({"request_id": pb.id, "approve": False}) == "Declined."
    assert owner_tools.pending_requests.invoke({}) == "Nothing is waiting for approval."


def test_approve_goes_through_booking(db):
    pb = _pending(db, caller_email="ravi@example.com")
    with (
        patch.object(owner_tools, "get_owner_calendar"),
        patch.object(owner_tools, "approve_pending", return_value="approved"),
    ):
        out = owner_tools.decide_request.invoke({"request_id": pb.id, "approve": True})
    assert "invite went to ravi@example.com" in out


def test_unknown_request_number():
    assert "no request" in owner_tools.decide_request.invoke({"request_id": 999, "approve": True})


def test_recent_calls_says_when_it_shows_only_some(db):
    now = datetime.now(UTC)
    for i in range(owner_tools.MAX_CALLS + 3):
        db.add(
            Call(
                provider_call_id=f"many{i}", from_e164="+919811111111", started_at=now - timedelta(minutes=i)
            )
        )
    db.commit()
    out = owner_tools.recent_calls.invoke({"days": 1})
    assert f"latest {owner_tools.MAX_CALLS} of {owner_tools.MAX_CALLS + 3}" in out
