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


def _say(client, msg, chat=OWNER_CHAT, update_id=None):
    msg = {"message_id": 9, "chat": {"id": int(chat)}, **msg}
    update = {"message": msg}
    if update_id is not None:
        update["update_id"] = update_id
    return client.post(
        "/api/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}
    )


def test_owner_text_goes_to_the_assistant(client):
    from app.services import owner_chat

    async def fake_reply(text, channel):
        assert (text, channel) == ("what's on tomorrow?", "telegram")
        return "Two meetings."

    with (
        patch.object(owner_chat, "reply", side_effect=fake_reply),
        patch.object(telegram, "send_message") as send,
        patch.object(telegram, "send_typing"),
    ):
        assert _say(client, {"text": "what's on tomorrow?"}).status_code == 200
    send.assert_called_once_with("Two meetings.")


def test_messages_from_other_chats_are_ignored(client):
    from app.services import owner_chat

    with patch.object(owner_chat, "reply") as rep, patch.object(telegram, "send_message") as send:
        _say(client, {"text": "hi"}, chat="2222")
    rep.assert_not_called()
    send.assert_not_called()


def test_voice_note_is_transcribed_then_answered(client):
    from app.services import owner_chat

    async def fake_transcribe(audio, content_type):
        assert audio == b"OGG"
        return "cancel my 3pm"

    async def fake_reply(text, channel):
        return f"heard: {text}"

    with (
        patch.object(telegram, "download_file", return_value=b"OGG"),
        patch.object(telegram_routes, "transcribe", side_effect=fake_transcribe),
        patch.object(owner_chat, "reply", side_effect=fake_reply),
        patch.object(telegram, "send_message") as send,
        patch.object(telegram, "send_typing"),
    ):
        _say(client, {"voice": {"file_id": "f1", "mime_type": "audio/ogg"}})
    send.assert_called_once_with("heard: cancel my 3pm")


def test_unclear_voice_note_asks_again(client):
    with (
        patch.object(telegram, "download_file", side_effect=RuntimeError("boom")),
        patch.object(telegram, "send_message") as send,
    ):
        _say(client, {"voice": {"file_id": "f1"}})
    assert "couldn't make out" in send.call_args.args[0]


def test_start_command_says_hello_without_the_llm(client):
    from app.services import owner_chat

    with patch.object(owner_chat, "reply") as rep, patch.object(telegram, "send_message") as send:
        _say(client, {"text": "/start"})
    rep.assert_not_called()
    assert send.call_args.args[0] == telegram_routes.HELLO


def test_retried_update_is_answered_once(client):
    from app.services import owner_chat

    async def fake_reply(text, channel):
        return "ok"

    with (
        patch.object(owner_chat, "reply", side_effect=fake_reply) as rep,
        patch.object(telegram, "send_message"),
        patch.object(telegram, "send_typing"),
    ):
        _say(client, {"text": "hi"}, update_id=4242)
        _say(client, {"text": "hi"}, update_id=4242)
    assert rep.call_count == 1


def test_long_replies_are_cut_to_telegrams_limit():
    with patch.object(telegram, "_post") as post:
        telegram.send_message("x" * 5000)
    assert len(post.call_args.args[1]["text"]) == telegram.MAX_TEXT


def test_reminder_done_button(client, db):
    from app.db.models import Task

    t = Task(text="Water plants")
    db.add(t)
    db.commit()
    with patch.object(telegram, "_post") as post:
        _press(client, f"task:{t.id}:done")
    assert db.get(Task, t.id).done_at is not None
    edited = [c for c in post.call_args_list if c.args[0] == "editMessageText"]
    assert "Done" in edited[0].args[1]["text"]


def test_unknown_button_kind_is_refused(client):
    with patch.object(telegram, "_post") as post:
        _press(client, "zz:1:done")
    assert post.call_args.args[1]["text"] == "Unknown action"


def test_a_failed_update_is_handled_when_telegram_retries(db):
    import asyncio

    from app.services import owner_chat

    calls = {"n": 0}

    async def flaky(text, channel):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return "ok"

    update = {"update_id": 7777, "message": {"message_id": 1, "chat": {"id": int(OWNER_CHAT)}, "text": "hi"}}
    with (
        patch.object(owner_chat, "reply", side_effect=flaky),
        patch.object(telegram, "send_message") as send,
        patch.object(telegram, "send_typing"),
    ):
        with pytest.raises(RuntimeError):
            asyncio.run(telegram_routes.webhook(update=update, x_telegram_bot_api_secret_token=SECRET, db=db))
        asyncio.run(telegram_routes.webhook(update=update, x_telegram_bot_api_secret_token=SECRET, db=db))
    send.assert_called_once_with("ok")


def test_calendar_down_alert_survives_a_database_error(monkeypatch):
    class BrokenDB:
        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(telegram, "SessionLocal", BrokenDB)
    monkeypatch.setattr(
        telegram, "get_owner_settings", lambda db: (_ for _ in ()).throw(RuntimeError("db down"))
    )
    with patch.object(telegram, "send_message") as send:
        telegram.notify_calendar_down()
    send.assert_called_once()


def test_calendar_down_fallback_throttle_when_the_database_is_down(monkeypatch):
    class BrokenDB:
        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(telegram, "SessionLocal", BrokenDB)
    monkeypatch.setattr(
        telegram, "get_owner_settings", lambda db: (_ for _ in ()).throw(RuntimeError("db down"))
    )
    monkeypatch.setattr(telegram, "_calendar_down_fallback", [])
    with patch.object(telegram, "send_message") as send:
        telegram.notify_calendar_down()
        telegram.notify_calendar_down()
    send.assert_called_once()


def test_post_reports_whether_telegram_accepted_it():
    from types import SimpleNamespace

    with patch.object(telegram.httpx, "post", return_value=SimpleNamespace(is_success=True, status_code=200)):
        assert telegram.send_message("hi") is True
    with patch.object(
        telegram.httpx, "post", return_value=SimpleNamespace(is_success=False, status_code=400)
    ):
        assert telegram.send_message("hi") is False
    with patch.object(telegram.httpx, "post", side_effect=RuntimeError("network")):
        assert telegram.send_message("hi") is False


def test_a_failed_reply_send_does_not_make_telegram_rerun_the_agent(db):
    import asyncio

    from app.services import owner_chat

    runs = []

    async def reply(text, channel):
        runs.append(text)
        return "Booked."

    update = {
        "update_id": 8888,
        "message": {"message_id": 1, "chat": {"id": int(OWNER_CHAT)}, "text": "book it"},
    }
    with (
        patch.object(owner_chat, "reply", side_effect=reply),
        patch.object(telegram.httpx, "post", side_effect=RuntimeError("telegram down")),
    ):
        # The send fails, but the webhook still answers ok, so Telegram doesn't redeliver.
        assert asyncio.run(
            telegram_routes.webhook(update=update, x_telegram_bot_api_secret_token=SECRET, db=db)
        ) == {"ok": True}
    assert runs == ["book it"]
