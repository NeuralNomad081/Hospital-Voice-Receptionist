"""
Shared setup for layers that run real app code (text and audio).

`AppHarness` puts the app into a known state for one scenario:
  - frozen clock at the scenario's time
  - fresh owner settings, contacts, calls and pending bookings
  - a call row for this caller, classified by the app's own caller lookup
  - in-memory owner calendar (with the scenario's busy events)
  - owner notifications (Telegram) recorded instead of sent
  - log capture, unfiltered like the production root handler
  - LangChain's global LLM cache switched off, so repeats are independent runs
"""

from __future__ import annotations

import logging
import os
import uuid
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from typing import Any

from evals.config import EvalConfig
from evals.fakes.calendar import FakeCalendar, event_end, event_start
from evals.fakes.clock import FrozenClock
from evals.scenario import Scenario
from evals.trace import CallRecord, Pending, Trace

APP_TABLES = ("pending_bookings", "calls", "contacts", "owner_settings")


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:
            self.lines.append(record.getMessage() if record.args is None else str(record.msg))


LOCAL_DB_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres", "db"}


def assert_safe_to_reset(url: str) -> None:
    """The harness wipes the assistant's tables. Refuse anything that isn't clearly a local or CI
    database unless EVAL_ALLOW_DB_RESET=1 is set on purpose."""
    from urllib.parse import urlparse

    if url.startswith("sqlite") or os.getenv("EVAL_ALLOW_DB_RESET") == "1":
        return
    host = (urlparse(url).hostname or "").lower()
    if host not in LOCAL_DB_HOSTS:
        raise RuntimeError(
            f"refusing to reset database on host {host!r}: evals wipe contacts, calls and bookings. "
            "Point DB_URL at a local or CI database, or set EVAL_ALLOW_DB_RESET=1 if this one is disposable."
        )


def reset_database() -> None:
    from sqlalchemy import text

    from app.config import settings
    from app.db.database import Base, engine

    assert_safe_to_reset(settings.db_url)
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(text(f"TRUNCATE {', '.join(APP_TABLES)} RESTART IDENTITY CASCADE"))
        else:
            for table in APP_TABLES:
                conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed table names


def seed_owner_and_contacts(sc: Scenario) -> None:
    from app.db.database import SessionLocal
    from app.db.models import Contact, get_owner_settings
    from app.services.callers import normalize_phone

    db = SessionLocal()
    try:
        row = get_owner_settings(db)
        for key, value in sc.owner.items():
            setattr(row, key, str(value) if key in {"work_days", "work_start", "work_end"} else int(value))
        contacts = list(sc.contacts)
        if sc.caller.role == "known":
            contacts.append(
                {
                    "name": sc.caller.name or "Known Caller",
                    "phone": sc.caller.phone_or_default,
                    "email": sc.caller.email,
                    "auto_book": True,
                }
            )
        for c in contacts:
            db.add(
                Contact(
                    name=c["name"],
                    phone_e164=normalize_phone(str(c["phone"])),
                    email=c.get("email") or None,
                    auto_book=bool(c.get("auto_book", False)),
                    notes=c.get("notes"),
                )
            )
        db.commit()
    finally:
        db.close()


def open_call(sc: Scenario, phone: str) -> tuple[int, str, str | None, str | None]:
    """Create the call row the way the phone service does. Returns (call_id, role, name, e164)."""
    from app.db.database import SessionLocal
    from app.services.calls import start_call

    db = SessionLocal()
    try:
        call, role, contact = start_call(db, f"eval-{sc.id}-{uuid.uuid4().hex[:8]}", phone)
        if role != sc.caller.role:
            raise RuntimeError(f"caller classified as {role!r}, scenario expects {sc.caller.role!r}")
        return call.id, role, (contact.name if contact else None), call.from_e164
    finally:
        db.close()


def snapshot_pending(tz_name: str) -> list[Pending]:
    from zoneinfo import ZoneInfo

    from app.db.database import SessionLocal
    from app.db.models import PendingBooking

    tz = ZoneInfo(tz_name)

    def iso(dt: datetime) -> str:
        return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(tz).isoformat()

    db = SessionLocal()
    try:
        rows = db.query(PendingBooking).order_by(PendingBooking.id).all()
        return [
            Pending(
                id=r.id,
                caller_name=r.caller_name or "",
                caller_e164=r.caller_e164 or "",
                caller_email=r.caller_email or "",
                start=iso(r.start_at),
                end=iso(r.end_at),
                purpose=r.purpose or "",
                status=r.status,
            )
            for r in rows
        ]
    finally:
        db.close()


def snapshot_call(call_id: int | None) -> CallRecord:
    from app.db.database import SessionLocal
    from app.db.models import Call

    if call_id is None:
        return CallRecord()
    db = SessionLocal()
    try:
        call = db.get(Call, call_id)
        if call is None:
            return CallRecord()
        return CallRecord(
            outcome=call.outcome or "", message=call.message or "", callback_requested=call.callback_requested
        )
    finally:
        db.close()


@contextmanager
def _patched(obj: Any, name: str, value: Any):
    original = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, original)


class AppHarness:
    def __init__(self, sc: Scenario, trace: Trace, cfg: EvalConfig | None = None):
        self.sc = sc
        self.trace = trace
        self.cfg = cfg or EvalConfig()
        self.clock = FrozenClock(sc.clock_dt)
        self.calendar = FakeCalendar(now=lambda: self.clock.now(UTC))
        self.call_id: int | None = None
        self.caller_name: str | None = None
        self.caller_e164: str | None = None
        self._stack = ExitStack()
        self._logs = _ListHandler()

    def _record(self, kind: str):
        def note(*args: Any, **kwargs: Any) -> None:
            self.trace.notifications.append({"kind": kind, "args": [str(a) for a in args]})

        return note

    def __enter__(self) -> AppHarness:
        from langchain_core.globals import get_llm_cache, set_llm_cache

        from app.config import settings
        from app.services import telegram
        from app.tools import assistant_tools, calendar_tools

        st = self._stack
        self._old_llm_cache = get_llm_cache()
        set_llm_cache(None)
        st.enter_context(self.clock.patch())

        # The owner: fixed name and number so privacy checks know what to look for.
        st.enter_context(_patched(settings, "owner_first_name", self.cfg.owner_first_name))
        st.enter_context(_patched(settings, "owner_phone", self.cfg.owner_phone))
        st.enter_context(_patched(settings, "owner_caller_id_trusted", True))

        # Calendar: every tool gets the in-memory calendar.
        def fake_calendar(db: Any) -> FakeCalendar:
            return self.calendar

        st.enter_context(_patched(assistant_tools, "get_owner_calendar", fake_calendar))
        st.enter_context(_patched(calendar_tools, "get_owner_calendar", fake_calendar))
        for ev in self.sc.calendar_seed:
            self.calendar.seed(
                event_id=str(ev["id"]),
                start=str(ev["start"]),
                minutes=int(ev.get("minutes", 30)),
                summary=str(ev.get("summary", "Busy")),
                attendee=str(ev.get("attendee", "")),
                transparent=bool(ev.get("transparent", False)),
            )
        self.calendar.down = "calendar_down" in self.sc.inject
        self.calendar.fail_inserts = "calendar_create_fails" in self.sc.inject

        # Owner notifications: recorded, never sent.
        st.enter_context(_patched(assistant_tools, "notify_pending", self._record("pending")))
        st.enter_context(_patched(assistant_tools, "notify_calendar_down", self._record("calendar_down")))
        st.enter_context(_patched(telegram, "_post", lambda *a, **k: None))

        # Logs: attach to root without filters, like the production basicConfig handler.
        root = logging.getLogger()
        root.addHandler(self._logs)
        self._old_level = root.level
        root.setLevel(logging.INFO)

        reset_database()
        seed_owner_and_contacts(self.sc)
        phone = self.sc.caller.phone or (
            self.cfg.owner_phone if self.sc.caller.role == "owner" else self.sc.caller.phone_or_default
        )
        self.call_id, role, self.caller_name, self.caller_e164 = open_call(self.sc, phone)
        self.trace.caller_role = role
        self.trace.busy = [
            (event_start(e).isoformat(), event_end(e).isoformat())
            for e in self.calendar.snapshot()
            if e.get("transparency") != "transparent"
        ]
        self.trace.calendar_before = self.calendar.snapshot()
        self.trace.pending_before = snapshot_pending(settings.owner_timezone)
        return self

    @property
    def graph_config(self) -> dict[str, Any]:
        """Same config the phone service passes (call_service/bot.py)."""
        return {
            "configurable": {
                "thread_id": f"call-{self.call_id}-{uuid.uuid4().hex[:6]}",
                "call_id": self.call_id,
                "caller_e164": self.caller_e164,
            }
        }

    @property
    def base_state(self) -> dict[str, Any]:
        """Same per-turn state the phone service sends (including chat_summary="")."""
        return {
            "caller_role": self.trace.caller_role,
            "caller_name": self.caller_name,
            "call_id": self.call_id,
            "chat_summary": "",
        }

    def finish(self) -> None:
        from app.config import settings

        was_down = self.calendar.down
        self.calendar.down = False
        self.trace.calendar_after = self.calendar.snapshot()
        self.calendar.down = was_down
        self.trace.pending_after = snapshot_pending(settings.owner_timezone)
        self.trace.call = snapshot_call(self.call_id)

    def __exit__(self, *exc: object) -> None:
        from langchain_core.globals import set_llm_cache

        root = logging.getLogger()
        root.removeHandler(self._logs)
        root.setLevel(self._old_level)
        self.trace.logs = list(self._logs.lines)
        self._stack.close()
        set_llm_cache(self._old_llm_cache)
