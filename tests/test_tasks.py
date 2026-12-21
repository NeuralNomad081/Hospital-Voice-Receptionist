"""To-dos, reminders, the daily briefing and the tick endpoint."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import task_routes
from app.config import settings
from app.db.database import get_db
from app.db.models import Task, get_owner_settings
from app.services import tasks
from app.services.calendar_service import CalendarUnavailable
from app.tools import task_tools
from app.tools.assistant_tools import ROLE_TOOLS

# 2027-01-18 is a Monday; 03:30 UTC is 09:00 in Asia/Kolkata.
NOW = datetime(2027, 1, 18, 3, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _setup(db, monkeypatch):
    monkeypatch.setattr(settings, "owner_timezone", "Asia/Kolkata")
    monkeypatch.setattr(task_tools, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(
        tasks.telegram, "send_message", lambda text, buttons=None: out.append((text, buttons)) or True
    )
    return out


def test_only_the_owner_gets_task_tools():
    names = {"add_task", "list_tasks", "complete_task", "delete_task"}
    assert names <= {t.name for t in ROLE_TOOLS["owner"]}
    for role in ("known", "unknown"):
        assert not names & {t.name for t in ROLE_TOOLS[role]}


def test_add_list_complete(db):
    assert task_tools.add_task.invoke({"text": "Buy milk"}).startswith("Saved as to-do")
    task_tools.add_task.invoke({"text": "Call the bank", "remind_at": "2099-01-05T10:00:00"})
    listed = task_tools.list_tasks.invoke({})
    assert "Buy milk" in listed and "Call the bank (reminder" in listed
    milk = db.query(Task).filter_by(text="Buy milk").one()
    assert task_tools.complete_task.invoke({"task_id": milk.id}) == "Done: Buy milk."
    assert "Buy milk" not in task_tools.list_tasks.invoke({})


def test_reminder_in_the_past_is_refused():
    assert "already passed" in task_tools.add_task.invoke({"text": "x", "remind_at": "2001-01-01T10:00:00"})


def test_due_reminder_is_sent_once_with_buttons(db, sent):
    db.add(Task(text="Stand-up", remind_at=NOW - timedelta(minutes=2)))
    db.add(Task(text="Later", remind_at=NOW + timedelta(hours=2)))
    db.commit()
    assert tasks.send_due_reminders(db, NOW) == 1
    assert tasks.send_due_reminders(db, NOW + timedelta(minutes=5)) == 0
    text, buttons = sent[0]
    assert text == "⏰ Reminder: Stand-up"
    assert [d for _, d in buttons[0]][0].endswith(":done")


def test_late_reminder_says_so(db, sent):
    db.add(Task(text="Pay rent", remind_at=NOW - timedelta(hours=2)))
    db.commit()
    tasks.send_due_reminders(db, NOW)
    assert "was due 7:00 AM" in sent[0][0]


def test_done_and_snooze_buttons(db, sent):
    t = Task(text="Stretch", remind_at=NOW - timedelta(minutes=1))
    db.add(t)
    db.commit()
    tasks.send_due_reminders(db, NOW)
    assert tasks.handle_button(db, t.id, "snooze", NOW).startswith("⏱ I'll remind you again at 10:00 AM")
    assert tasks.send_due_reminders(db, NOW + timedelta(minutes=30)) == 0
    assert tasks.send_due_reminders(db, NOW + timedelta(hours=1)) == 1
    assert tasks.handle_button(db, t.id, "done", NOW) == "✅ Done."
    assert db.get(Task, t.id).done_at is not None


class _Cal:
    def __init__(self, events=None, down=False):
        self.events, self.down = events or [], down

    def list_upcoming(self, days_ahead=7):
        if self.down:
            raise CalendarUnavailable("down")
        return self.events


def test_briefing_lists_today_and_open_tasks(db, sent):
    db.add(Task(text="Send invoice"))
    db.commit()
    events = [
        {"summary": "Design review", "start": {"dateTime": "2027-01-18T11:00:00+05:30"}},
        {"summary": "Tomorrow thing", "start": {"dateTime": "2027-01-19T11:00:00+05:30"}},
    ]
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal(events)):
        assert tasks.send_briefing_if_due(db, NOW) is True
        assert tasks.send_briefing_if_due(db, NOW + timedelta(hours=1)) is False  # once a day
    text = sent[0][0]
    assert "Monday, 18 January" in text
    assert "11:00 AM Design review" in text and "Tomorrow thing" not in text
    assert "Send invoice" in text


def test_briefing_waits_for_its_time_and_can_be_off(db, sent):
    row = get_owner_settings(db)
    row.briefing_time = "10:00"
    db.commit()
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal()):
        assert tasks.send_briefing_if_due(db, NOW) is False
        row.briefing_time = ""
        db.commit()
        assert tasks.send_briefing_if_due(db, NOW + timedelta(hours=3)) is False
    assert sent == []


def test_briefing_when_calendar_is_down(db, sent):
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal(down=True)):
        tasks.send_briefing_if_due(db, NOW)
    assert "couldn't reach your calendar" in sent[0][0]


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(task_routes.router)
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_tick_needs_the_secret(client, monkeypatch):
    monkeypatch.setattr(settings, "cron_secret", "")
    assert client.post("/api/tasks/tick", headers={"X-Cron-Secret": ""}).status_code == 403
    monkeypatch.setattr(settings, "cron_secret", "c")
    assert client.post("/api/tasks/tick", headers={"X-Cron-Secret": "nope"}).status_code == 403


def test_tick_runs(client, monkeypatch):
    monkeypatch.setattr(settings, "cron_secret", "c")
    with patch.object(tasks, "tick", return_value={"reminders": 0, "briefing": False}):
        r = client.post("/api/tasks/tick", headers={"X-Cron-Secret": "c"})
    assert r.json() == {"reminders": 0, "briefing": False}


def test_a_reminder_claimed_by_another_tick_is_not_sent_again(db, sent):
    t = Task(text="Overlap", remind_at=NOW - timedelta(minutes=1))
    db.add(t)
    db.commit()
    real_query = db.query
    raced = {}

    def query(*args):
        q = real_query(*args)
        if args == (Task,) and not raced:
            # Another tick claims the row between our select and our claim.
            raced["x"] = True
            rows = q.filter(Task.reminded_at.is_(None)).all()
            real_query(Task).filter(Task.id == t.id).update({Task.reminded_at: NOW})
            db.commit()

            class Fixed:
                def __getattr__(self, name):
                    return lambda *a, **k: self

                def all(self):
                    return rows

            return Fixed()
        return q

    with patch.object(db, "query", side_effect=query):
        assert tasks.send_due_reminders(db, NOW) == 0
    assert sent == []


def test_overlapping_briefings_send_once(db, sent):
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal()):
        real_build = tasks.build_briefing

        def build_and_race(db_, now):
            text = real_build(db_, now)
            # Another tick claims today while this one is building.
            row = get_owner_settings(db_)
            row.briefing_sent_on = now.astimezone(tasks._tz()).date().isoformat()
            db_.commit()
            return text

        with patch.object(tasks, "build_briefing", side_effect=build_and_race):
            assert tasks.send_briefing_if_due(db, NOW) is False
    assert sent == []


def test_a_failed_briefing_is_retried_next_tick(db, sent):
    with patch.object(tasks, "build_briefing", side_effect=RuntimeError("boom")), pytest.raises(RuntimeError):
        tasks.send_briefing_if_due(db, NOW)
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal()):
        assert tasks.send_briefing_if_due(db, NOW + timedelta(minutes=5)) is True


def test_all_day_events_are_in_the_briefing(db, sent):
    events = [
        {"summary": "Holiday", "start": {"date": "2027-01-18"}},
        {"summary": "Not today", "start": {"date": "2027-01-19"}},
        {"summary": "Stand-up", "start": {"dateTime": "2027-01-18T10:00:00+05:30"}},
    ]
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal(events)):
        assert tasks.send_briefing_if_due(db, NOW) is True
    text = sent[0][0]
    assert "All day: Holiday" in text and "10:00 AM Stand-up" in text and "Not today" not in text


def test_snoozing_a_done_reminder_does_not_promise_one(db):
    t = Task(text="Done already", done_at=NOW)
    db.add(t)
    db.commit()
    assert "already done" in tasks.handle_button(db, t.id, "snooze", NOW)
    assert db.get(Task, t.id).remind_at is None


def test_an_undelivered_briefing_is_retried(db, monkeypatch):
    attempts = []
    monkeypatch.setattr(
        tasks.telegram, "send_message", lambda text, buttons=None: attempts.append(text) and False
    )
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal()):
        assert tasks.send_briefing_if_due(db, NOW) is False
        monkeypatch.setattr(
            tasks.telegram, "send_message", lambda text, buttons=None: attempts.append(text) or True
        )
        assert tasks.send_briefing_if_due(db, NOW + timedelta(minutes=5)) is True
    assert len(attempts) == 2


def test_a_reminder_snoozed_mid_tick_is_not_sent(db, sent):
    t = Task(text="Snoozed in between", remind_at=NOW - timedelta(minutes=1))
    db.add(t)
    db.commit()
    real_all = type(db.query(Task)).all

    def all_then_snooze(q):
        rows = real_all(q)
        if rows and not getattr(all_then_snooze, "done", False):
            all_then_snooze.done = True
            tasks.handle_button(db, t.id, "snooze", NOW)  # owner taps "In 1 hour" now
        return rows

    with patch.object(type(db.query(Task)), "all", all_then_snooze):
        assert tasks.send_due_reminders(db, NOW) == 0
    assert sent == []


def test_all_day_events_keep_calendar_order(db, sent):
    events = [
        {"summary": "Alpha", "start": {"date": "2027-01-18"}},
        {"summary": "Beta", "start": {"date": "2027-01-18"}},
    ]
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal(events)):
        tasks.send_briefing_if_due(db, NOW)
    text = sent[0][0]
    assert text.index("All day: Alpha") < text.index("All day: Beta")


def test_a_briefing_send_that_raises_is_retried(db, monkeypatch):
    def boom(text, buttons=None):
        raise RuntimeError("timeout")

    monkeypatch.setattr(tasks.telegram, "send_message", boom)
    with patch.object(tasks, "get_owner_calendar", return_value=_Cal()):
        assert tasks.send_briefing_if_due(db, NOW) is False
        monkeypatch.setattr(tasks.telegram, "send_message", lambda text, buttons=None: True)
        assert tasks.send_briefing_if_due(db, NOW + timedelta(minutes=5)) is True
