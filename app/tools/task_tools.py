"""
task_tools.py
Owner-only tools for to-dos and reminders. Reminders go out on Telegram.
"""

from datetime import UTC, datetime

from langchain_core.tools import tool

from app.db.database import SessionLocal
from app.db.models import Task
from app.services.tasks import open_tasks
from app.tools.calendar_tools import parse_local_datetime, speak_time


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@tool
def add_task(text: str, remind_at: str = "") -> str:
    """Save a to-do for the owner. Give remind_at (ISO 8601 local time) to also send a
    Telegram reminder then; leave it empty for a plain to-do."""
    text = text.strip()
    if not text:
        return "There's nothing to save."
    when = None
    if remind_at:
        try:
            when = parse_local_datetime(remind_at)
        except ValueError:
            return "That time wasn't understood. Use ISO format like 2027-01-04T15:00:00."
        if when <= datetime.now(UTC):
            return "That time has already passed. Pick a later one."
    db = SessionLocal()
    try:
        task = Task(text=text[:500], remind_at=when)
        db.add(task)
        db.commit()
        return f"Saved as to-do {task.id}." + (f" I'll remind you {speak_time(when)}." if when else "")
    finally:
        db.close()


@tool
def list_tasks() -> str:
    """List the owner's open to-dos and reminders, with their numbers."""
    db = SessionLocal()
    try:
        tasks = open_tasks(db)
        if not tasks:
            return "No open to-dos."
        return "\n".join(
            f"{t.id}. {t.text}" + (f" (reminder {speak_time(_aware(t.remind_at))})" if t.remind_at else "")
            for t in tasks
        )
    finally:
        db.close()


@tool
def complete_task(task_id: int) -> str:
    """Mark a to-do done by its number from list_tasks. This also stops its reminder."""
    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if task is None:
            return "There's no to-do with that number."
        task.done_at = task.done_at or datetime.now(UTC)
        db.commit()
        return f"Done: {task.text}."
    finally:
        db.close()


@tool
def delete_task(task_id: int) -> str:
    """Delete a to-do by its number. Confirm with the owner first."""
    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if task is None:
            return "There's no to-do with that number."
        db.delete(task)
        db.commit()
        return "Deleted."
    finally:
        db.close()


TASK_TOOLS = [add_task, list_tasks, complete_task, delete_task]
