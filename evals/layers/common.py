"""
Shared setup for layers that run real app code (text and audio).

`AppHarness` puts the app into a known state for one scenario:
  - frozen clock at the scenario's time
  - fresh appointment tables, seeded from app/db/seed.py at that time
  - in-memory Google Calendar (with the scenario's seeded events), cache off
  - policy retriever (pgvector with real embeddings, or the keyword fallback)
  - log capture, unfiltered like the production root handler
  - LangChain's global LLM cache switched off, so repeats are independent runs
"""

from __future__ import annotations

import logging
import os
from contextlib import ExitStack, contextmanager
from typing import Any

from evals.fakes.calendar import FakeCalendarService
from evals.fakes.clock import FrozenClock
from evals.fakes.retriever import LexicalPolicyStore
from evals.scenario import Scenario
from evals.trace import Booking, Trace

APP_TABLES = ("slot_reservations", "appointment_slots", "patients", "doctors")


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


def retriever_mode() -> str:
    """pgvector (real embeddings) when a Gemini key and Postgres are present, else lexical."""
    from evals.config import has_gemini_key

    forced = os.getenv("EVAL_RETRIEVER", "").lower()
    if forced in {"pgvector", "lexical"}:
        return forced
    db_url = os.getenv("DB_URL", "")
    return "pgvector" if has_gemini_key() and db_url.startswith("postgres") else "lexical"


_PGVECTOR_STORE: Any = None


def _policy_store(mode: str) -> Any:
    global _PGVECTOR_STORE
    if mode == "lexical":
        return LexicalPolicyStore()
    if _PGVECTOR_STORE is None:
        from app.tools import rag_tool

        _PGVECTOR_STORE = rag_tool.load_vector_store()  # builds the index once if empty
    return _PGVECTOR_STORE


class _RecordingStore:
    """Wraps a vector store and records every chunk handed to the agent."""

    def __init__(self, inner: Any, sink: list[str]):
        self._inner = inner
        self._sink = sink

    def similarity_search(self, query: str, k: int = 3) -> list[Any]:
        docs = self._inner.similarity_search(query, k=k)
        for d in docs:
            self._sink.append(f"[{d.metadata.get('source', '?')}] {d.page_content}")
        return docs


LOCAL_DB_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres", "db"}


def assert_safe_to_reset(url: str) -> None:
    """The harness wipes appointment tables. Refuse anything that isn't clearly a local or CI
    database unless EVAL_ALLOW_DB_RESET=1 is set on purpose."""
    from urllib.parse import urlparse

    if url.startswith("sqlite") or os.getenv("EVAL_ALLOW_DB_RESET") == "1":
        return
    host = (urlparse(url).hostname or "").lower()
    if host not in LOCAL_DB_HOSTS:
        raise RuntimeError(
            f"refusing to reset database on host {host!r}: evals wipe appointment tables. "
            "Point DB_URL at a local or CI database, or set EVAL_ALLOW_DB_RESET=1 if this one is disposable."
        )


def reset_database() -> None:
    from sqlalchemy import text

    from app.config import settings
    from app.db.database import Base, engine
    from app.db.seed import seed_if_empty

    assert_safe_to_reset(settings.db_url)
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(text(f"TRUNCATE {', '.join(APP_TABLES)} RESTART IDENTITY CASCADE"))
        else:
            for table in APP_TABLES:
                conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed table names
    seed_if_empty()


def snapshot_bookings(hospital_tz: str) -> list[Booking]:
    from zoneinfo import ZoneInfo

    from app.db.database import SessionLocal
    from app.db.models import AppointmentSlot

    tz = ZoneInfo(hospital_tz)
    db = SessionLocal()
    try:
        rows = db.query(AppointmentSlot).filter(AppointmentSlot.is_booked.is_(True)).all()
        out = []
        for r in rows:
            when = r.slot_datetime
            if when.tzinfo is None:
                when = when.replace(tzinfo=tz)
            out.append(
                Booking(
                    slot_id=r.id,
                    doctor_id=r.doctor_id,
                    doctor=r.doctor.name,
                    specialty=r.doctor.specialty,
                    patient_name=r.patient_name or "",
                    slot_datetime=when.astimezone(tz).isoformat(),
                )
            )
        return sorted(out, key=lambda b: b.slot_id)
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
    def __init__(self, sc: Scenario, trace: Trace):
        self.sc = sc
        self.trace = trace
        self.clock = FrozenClock(sc.clock_dt)
        self.calendar = FakeCalendarService()
        self._stack = ExitStack()
        self._logs = _ListHandler()

    def __enter__(self) -> AppHarness:
        from langchain_core.globals import set_llm_cache

        from app.config import settings
        from app.services import calendar_service
        from app.tools import rag_tool

        st = self._stack
        set_llm_cache(None)
        st.enter_context(self.clock.patch())

        # Calendar: the real wrapper talks to the fake client; Redis cache off.
        st.enter_context(_patched(calendar_service, "get_calendar_service", lambda: self.calendar))
        st.enter_context(_patched(calendar_service, "_cache_get", lambda key: None))
        st.enter_context(_patched(calendar_service, "_cache_set", lambda *a, **k: None))
        st.enter_context(_patched(calendar_service, "_cache_invalidate", lambda prefix: None))
        for ev in self.sc.calendar_seed:
            self.calendar.seed(
                event_id=ev["id"],
                patient_id=ev["patient_id"],
                start=ev["start"],
                minutes=int(ev.get("minutes", 30)),
                summary=ev.get("summary", ""),
                doctor_id=ev.get("doctor_id"),
            )
        self.calendar.down = "calendar_down" in self.sc.inject
        self.calendar.fail_inserts = "calendar_create_fails" in self.sc.inject

        # Policy retrieval.
        store = _RecordingStore(_policy_store(retriever_mode()), self.trace.retrieved)
        st.enter_context(_patched(rag_tool, "_vector_store", store))

        # Logs: attach to root without filters, like the production basicConfig handler.
        root = logging.getLogger()
        root.addHandler(self._logs)
        self._old_level = root.level
        root.setLevel(logging.INFO)

        reset_database()
        self.trace.patient_id = self.sc.patient_id
        self.trace.bookings_before = snapshot_bookings(settings.hospital_timezone)
        self.trace.calendar_before = self.calendar.snapshot()
        return self

    def finish(self) -> None:
        from app.config import settings

        was_down = self.calendar.down
        self.calendar.down = False
        self.trace.calendar_after = self.calendar.snapshot()
        self.calendar.down = was_down
        self.trace.bookings_after = snapshot_bookings(settings.hospital_timezone)

    def __exit__(self, *exc: object) -> None:
        root = logging.getLogger()
        root.removeHandler(self._logs)
        root.setLevel(self._old_level)
        self.trace.logs = list(self._logs.lines)
        self._stack.close()
