# ruff: noqa: PLC0415 - each test imports the module it pins, next to the pin
"""Regression tests for the final whole-branch review findings (C1, I1–I6)."""

import asyncio
import io
import logging
import threading
import time
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db.models import Call, PendingBooking
from app.services import booking, calls
from tests.fakes import FakeCalendar

IST = ZoneInfo("Asia/Kolkata")
MON = datetime(2027, 1, 4, tzinfo=IST)
NOW = MON.replace(hour=8)
SECRET = "stream-secret"


# ---------------------------------------------------------------- C1: stream authentication


@pytest.fixture
def stream_secret(monkeypatch):
    monkeypatch.setattr(settings, "call_stream_secret", SECRET)


def test_stream_rejected_when_secret_unset(monkeypatch):
    from call_service.stream_auth import authorize_stream

    monkeypatch.setattr(settings, "call_stream_secret", "")
    assert authorize_stream("exotel", {"key": ""}, "+919876543210") == (False, None)


def test_exotel_stream_requires_key(stream_secret):
    from call_service.stream_auth import authorize_stream

    assert authorize_stream("exotel", {}, "+919876543210") == (False, None)
    assert authorize_stream("exotel", {"key": "wrong"}, "+919876543210") == (False, None)
    assert authorize_stream("exotel", {"key": SECRET}, "+919876543210") == (True, "+919876543210")


def test_plivo_stream_needs_signed_from(stream_secret):
    from call_service.stream_auth import authorize_stream, sign_stream_params

    q = sign_stream_params("+919876543210")
    assert authorize_stream("plivo", q, None) == (True, "+919876543210")
    assert authorize_stream("plivo", {**q, "from": "+919999900000"}, None) == (False, None)
    assert authorize_stream("plivo", {"from": "+919876543210"}, None) == (False, None)
    with patch("call_service.stream_auth.time.time", return_value=time.time() + 600):
        assert authorize_stream("plivo", q, None) == (False, None)


def test_plivo_answer_requires_key(stream_secret):
    from call_service.server import app

    client = TestClient(app)
    assert client.post("/plivo/answer", data={"From": "+919876543210"}).status_code == 403
    r = client.post(
        f"/plivo/answer?key={SECRET}", data={"From": "+919876543210"}, headers={"host": "calls.example.com"}
    )
    assert r.status_code == 200
    assert "sig=" in r.text and "key=" not in r.text


# ---------------------------------------------------------------- I1: concurrent approvals / bookings


def _pending(db, cal, h=15, call_id=None, number="+919876543210"):
    return booking.create_pending(
        db, cal, call_id, MON.replace(hour=h), 30, "Asha", number, "Intro", "a@example.com", NOW
    )


def test_approve_claim_is_atomic(db):
    """A second approval arriving while the first is creating the event must not create another."""
    cal = FakeCalendar()
    pid = _pending(db, cal).pending_id
    inner = {}
    original_create = cal.create_event

    def create_and_race(*args):
        if not inner:
            inner["started"] = True
            inner["result"] = booking.approve_pending(db, cal, pid, NOW)  # concurrent second press
        return original_create(*args)

    cal.create_event = create_and_race
    assert booking.approve_pending(db, cal, pid, NOW) == "approved"
    assert inner["result"] == "already_decided"
    assert len(cal.events) == 1


def test_approve_failure_reverts_claim(db):
    cal = FakeCalendar()
    pid = _pending(db, cal).pending_id
    cal.unavailable = True
    assert booking.approve_pending(db, cal, pid, NOW) == "calendar_unavailable"
    assert db.get(PendingBooking, pid).status == "pending"


def test_booking_lock_on_postgres():
    db = MagicMock()
    db.get_bind.return_value.dialect.name = "postgresql"
    booking._lock(db)
    assert "pg_advisory_xact_lock" in str(db.execute.call_args.args[0])
    sqlite_db = MagicMock()
    sqlite_db.get_bind.return_value.dialect.name = "sqlite"
    booking._lock(sqlite_db)
    sqlite_db.execute.assert_not_called()


# ---------------------------------------------------------------- I3: hold limits and durations


def test_one_open_request_per_call(db):
    cal = FakeCalendar()
    call = Call(provider_call_id="c1")
    db.add(call)
    db.commit()
    assert _pending(db, cal, 11, call.id).reason == "pending"
    assert _pending(db, cal, 15, call.id).reason == "limit_reached"


def test_two_open_requests_per_number(db):
    cal = FakeCalendar()
    assert _pending(db, cal, 11).reason == "pending"
    assert _pending(db, cal, 13).reason == "pending"
    assert _pending(db, cal, 15).reason == "limit_reached"
    assert _pending(db, cal, 17, number="+919811111111").reason == "pending"


@pytest.mark.parametrize("minutes", [0, -30, 5, 300])
def test_duration_bounds(db, minutes):
    cal = FakeCalendar()
    start = MON.replace(hour=15)
    assert booking.book_now(db, cal, None, start, minutes, "R", "x", None, NOW).reason == "bad_duration"
    assert (
        booking.create_pending(db, cal, None, start, minutes, "R", None, "x", None, NOW).reason
        == "bad_duration"
    )
    assert cal.events == []


def test_limit_reached_is_spoken():
    from app.services.booking import BookingResult
    from app.tools import assistant_tools as at

    with (
        patch.object(at, "SessionLocal"),
        patch.object(at, "get_owner_calendar"),
        patch.object(at, "create_pending", return_value=BookingResult(False, "limit_reached")),
    ):
        out = at.request_booking.invoke(
            {"start": "2027-01-04T15:00:00", "duration_minutes": 30, "caller_name": "A", "purpose": "x"},
            config={"configurable": {}},
        )
    assert "already" in out.lower()


# ---------------------------------------------------------------- I4: logging leaks


def test_pii_filter_redacts_child_loggers_and_bot_token():
    from app.logging_filters import install_pii_filter

    root = logging.getLogger()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.addHandler(handler)
    old_level = root.level
    root.setLevel(logging.INFO)
    try:
        install_pii_filter()
        logging.getLogger("some.child").warning(
            "call from +919876543210 a@b.com via https://api.telegram.org/bot123456:ABC-def_ghi/sendMessage"
        )
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
    out = stream.getvalue()
    assert "9876543210" not in out
    assert "a@b.com" not in out
    assert "ABC-def_ghi" not in out
    assert logging.getLogger("httpx").level >= logging.WARNING


def test_loguru_output_is_redacted():
    from loguru import logger as loguru_logger

    from call_service.server import configure_loguru

    lines: list[str] = []
    configure_loguru(sink=lines.append)
    loguru_logger.info("Parsed - Data: {'from': '+919876543210'}")
    loguru_logger.debug("debug noise")
    assert lines and "9876543210" not in "".join(lines)
    assert not any("debug noise" in line for line in lines)


# ---------------------------------------------------------------- I5: blocking I/O off the loop


def test_telegram_button_presses_run_off_the_event_loop(db, monkeypatch):
    import asyncio

    from app.api import telegram_routes
    from app.config import settings

    monkeypatch.setattr(settings, "telegram_webhook_secret", "s")
    monkeypatch.setattr(settings, "telegram_owner_chat_id", "1")
    seen = {}

    def record(db_, cq):
        seen["thread"] = threading.get_ident()

    monkeypatch.setattr(telegram_routes, "_callback", record)
    update = {
        "update_id": 991,
        "callback_query": {"id": "c", "data": "pb:1:approve", "message": {"chat": {"id": 1}}},
    }

    async def run():
        seen["loop"] = threading.get_ident()
        await telegram_routes.webhook(update=update, x_telegram_bot_api_secret_token="s", db=db)

    asyncio.run(run())
    assert seen["thread"] != seen["loop"]


def test_end_call_notifies_off_the_event_loop(db):
    call, _, _ = calls.start_call(db, "CA9", None)
    seen = {}

    def record(call_id):
        seen["thread"] = threading.get_ident()

    async def run():
        seen["loop"] = threading.get_ident()
        with (
            patch.object(calls, "summarize_transcript", return_value="s"),
            patch.object(calls, "notify_call_summary", side_effect=record),
        ):
            await calls.end_call(db, call.id, [])

    asyncio.run(run())
    assert seen["thread"] != seen["loop"]


def test_open_call_runs_off_the_event_loop():
    from call_service import bot

    seen = {}

    def fake_open(call_id, from_raw):
        seen["thread"] = threading.get_ident()
        return 1, "unknown", None, None

    async def run():
        seen["loop"] = threading.get_ident()
        with patch.object(bot, "_open_call_sync", side_effect=fake_open):
            return await bot.open_call("CA1", "+919876543210")

    assert asyncio.run(run()) == (1, "unknown", None, None)
    assert seen["thread"] != seen["loop"]


# ---------------------------------------------------------------- I6: migration matches models


def test_migrations_match_models(tmp_path, monkeypatch):
    from alembic.config import Config

    from alembic import command

    url = f"sqlite:///{tmp_path / 'm.db'}"
    monkeypatch.setattr(settings, "db_url", url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    command.check(cfg)
