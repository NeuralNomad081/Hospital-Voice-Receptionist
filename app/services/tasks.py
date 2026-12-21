"""
tasks.py
To-dos, reminders and the daily briefing.

Nothing here runs on its own: an outside scheduler (the free GitHub Actions cron in
.github/workflows/tick.yml, or any pinger) calls POST /api/tasks/tick every few minutes,
and tick() sends whatever is due. Each reminder and each day's briefing is sent once.
"""

import logging
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config import settings
from app.db.models import Call, PendingBooking, Task, get_owner_settings
from app.services import telegram
from app.services.calendar_service import CalendarUnavailable, get_owner_calendar

logger = logging.getLogger(__name__)

# A reminder that is this late (the scheduler was down) is still sent, marked late.
LATE_AFTER = timedelta(minutes=30)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.owner_timezone)


def _clock(dt: datetime) -> str:
    return _aware(dt).astimezone(_tz()).strftime("%I:%M %p").lstrip("0")


def open_tasks(db) -> list[Task]:
    return (
        db.query(Task)
        .filter(Task.done_at.is_(None))
        .order_by(Task.remind_at.is_(None), Task.remind_at, Task.id)
        .all()
    )


def send_due_reminders(db, now: datetime) -> int:
    due = (
        db.query(Task)
        .filter(
            Task.done_at.is_(None),
            Task.reminded_at.is_(None),
            Task.remind_at.isnot(None),
            Task.remind_at <= now,
        )
        .order_by(Task.remind_at)
        .all()
    )
    for task in due:
        # Mark first: a reminder sent twice is worse than one lost to a Telegram outage.
        task.reminded_at = now
        db.commit()
        late = now - _aware(task.remind_at) > LATE_AFTER
        text = f"⏰ Reminder: {task.text}" + (f" (was due {_clock(task.remind_at)})" if late else "")
        telegram.send_message(
            text, [[("✅ Done", f"task:{task.id}:done"), ("⏱ In 1 hour", f"task:{task.id}:snooze")]]
        )
    return len(due)


def _today_events(db, local_now: datetime) -> list[str] | None:
    try:
        events = get_owner_calendar(db).list_upcoming(days_ahead=1)
    except CalendarUnavailable:
        return None
    lines = []
    for ev in events:
        start = datetime.fromisoformat(ev["start"]["dateTime"].replace("Z", "+00:00"))
        if _aware(start).astimezone(_tz()).date() == local_now.date():
            lines.append(f"• {_clock(start)} {ev.get('summary') or '(no title)'}")
    return lines


def build_briefing(db, now: datetime) -> str:
    local = now.astimezone(_tz())
    parts = [f"☀️ Good morning! Here's {local.strftime('%A, %d %B')}."]

    events = _today_events(db, local)
    if events is None:
        parts.append("📅 I couldn't reach your calendar. Reconnect it from Settings.")
    elif events:
        parts.append("📅 Today:\n" + "\n".join(events))
    else:
        parts.append("📅 Nothing on the calendar today.")

    tasks = open_tasks(db)
    if tasks:
        shown = [f"• {t.text}" + (f" ({_clock(t.remind_at)})" if t.remind_at else "") for t in tasks[:10]]
        more = f"\n…and {len(tasks) - 10} more" if len(tasks) > 10 else ""
        parts.append("📝 To-do:\n" + "\n".join(shown) + more)

    pending = db.query(PendingBooking).filter(PendingBooking.status == "pending").count()
    if pending:
        parts.append(f"⏳ {pending} meeting request{'s' if pending > 1 else ''} waiting for you.")

    since = now - timedelta(days=1)
    calls = db.query(Call).filter(Call.started_at >= since).all()
    messages = [c for c in calls if c.message]
    if calls:
        line = f"📞 {len(calls)} call{'s' if len(calls) > 1 else ''} since yesterday"
        line += f", {len(messages)} with a message." if messages else "."
        parts.append(line)
    return "\n\n".join(parts)


def send_briefing_if_due(db, now: datetime) -> bool:
    row = get_owner_settings(db)
    if not row.briefing_time:
        return False
    local = now.astimezone(_tz())
    if row.briefing_sent_on == local.date().isoformat() or local.time() < time.fromisoformat(
        row.briefing_time
    ):
        return False
    row.briefing_sent_on = local.date().isoformat()
    db.commit()
    telegram.send_message(build_briefing(db, now))
    return True


def tick(db, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    return {"reminders": send_due_reminders(db, now), "briefing": send_briefing_if_due(db, now)}


def handle_button(db, task_id: int, action: str, now: datetime) -> str:
    task = db.get(Task, task_id)
    if task is None:
        return "That reminder is gone."
    if action == "done":
        task.done_at = task.done_at or now
        db.commit()
        return "✅ Done."
    task.remind_at, task.reminded_at = now + timedelta(hours=1), None
    db.commit()
    return f"⏱ I'll remind you again at {_clock(task.remind_at)}."
