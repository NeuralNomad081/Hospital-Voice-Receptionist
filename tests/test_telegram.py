from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import telegram_routes
from app.config import settings
from app.db.database import get_db
from app.db.models import PendingBooking
from app.services import telegram

SECRET = "s3cret"
OWNER_CHAT = "1111"


@pytest.fixture(autouse=True)
def cfg(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", "TOKEN")
    monkeypatch.setattr(settings, "telegram_owner_chat_id", OWNER_CHAT)
    monkeypatch.setattr(settings, "telegram_webhook_secret", SECRET)


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(telegram_routes.router)
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def _press(client, data, chat=OWNER_CHAT, secret=SECRET):
    update = {
        "callback_query": {"id": "cb1", "data": data, "message": {"message_id": 5, "chat": {"id": int(chat)}}}
    }
    return client.post(
        "/api/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": secret}
    )


def test_webhook_rejects_bad_secret(client):
    assert _press(client, "pb:1:approve", secret="nope").status_code == 403


def test_webhook_ignores_foreign_chat(client):
    with patch.object(telegram_routes, "approve_pending") as ap, patch.object(telegram, "_post"):
        r = _press(client, "pb:1:approve", chat="2222")
    assert r.status_code == 200
    ap.assert_not_called()


def test_webhook_approve(client):
    with (
        patch.object(telegram_routes, "get_owner_calendar"),
        patch.object(telegram_routes, "approve_pending", return_value="approved") as ap,
        patch.object(telegram, "_post") as post,
    ):
        _press(client, "pb:7:approve")
    assert ap.call_args.args[2] == 7
    edits = [c for c in post.call_args_list if c.args[0] == "editMessageText"]
    assert "Approved" in edits[0].args[1]["text"]


def test_webhook_double_press(client):
    with (
        patch.object(telegram_routes, "get_owner_calendar"),
        patch.object(telegram_routes, "approve_pending", return_value="already_decided"),
        patch.object(telegram, "_post") as post,
    ):
        _press(client, "pb:7:approve")
    edits = [c for c in post.call_args_list if c.args[0] == "editMessageText"]
    assert "Already handled" in edits[0].args[1]["text"]


def test_webhook_other_time_declines_and_shares_contact(client, db):
    pb = PendingBooking(
        caller_name="Asha",
        caller_e164="+919876543210",
        caller_email="a@example.com",
        start_at=datetime(2027, 1, 4, 9, 30, tzinfo=UTC),
        end_at=datetime(2027, 1, 4, 10, tzinfo=UTC),
        purpose="Intro",
    )
    db.add(pb)
    db.commit()
    with patch.object(telegram, "_post") as post:
        _press(client, f"pb:{pb.id}:other")
    db.refresh(pb)
    assert pb.status == "declined"
    text = [c for c in post.call_args_list if c.args[0] == "editMessageText"][0].args[1]["text"]
    assert "+919876543210" in text and "a@example.com" in text


def test_notify_pending_buttons(db):
    pb = PendingBooking(
        caller_name="Asha",
        caller_e164="+919876543210",
        start_at=datetime(2027, 1, 4, 9, 30, tzinfo=UTC),
        end_at=datetime(2027, 1, 4, 10, tzinfo=UTC),
        purpose="Intro",
    )
    db.add(pb)
    db.commit()
    with patch.object(telegram, "SessionLocal", return_value=db), patch.object(telegram, "_post") as post:
        db.close = lambda: None
        telegram.notify_pending(pb.id)
    payload = post.call_args.args[1]
    assert payload["chat_id"] == OWNER_CHAT
    data = [b["callback_data"] for row in payload["reply_markup"]["inline_keyboard"] for b in row]
    assert data == [f"pb:{pb.id}:approve", f"pb:{pb.id}:decline", f"pb:{pb.id}:other"]
    assert "03:00 PM" in payload["text"]


def test_send_failure_is_swallowed():
    with patch.object(telegram.httpx, "post", side_effect=RuntimeError("down")):
        telegram.send_message("hi")


def test_calendar_down_alert_is_sent_at_most_once_an_hour(db, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.db.models import get_owner_settings
    from app.services import telegram

    sent = []
    monkeypatch.setattr(telegram, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(telegram, "send_message", lambda text, buttons=None: sent.append(text))
    telegram.notify_calendar_down()
    telegram.notify_calendar_down()
    assert len(sent) == 1
    row = get_owner_settings(db)
    row.calendar_down_alerted_at = datetime.now(UTC) - timedelta(hours=2)
    db.commit()
    telegram.notify_calendar_down()
    assert len(sent) == 2
