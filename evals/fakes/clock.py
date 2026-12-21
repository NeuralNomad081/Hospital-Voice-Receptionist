"""
Frozen, movable clock.

The app reads the time with `datetime.now(...)` in several modules (system
prompt date, free-slot search, pending expiry, call timestamps, calendar window).
Without pinning it, "tomorrow" answers and slot lists change on every run.

`FrozenClock.patch()` swaps the `datetime` name inside those modules for a
subclass whose `now()` returns the clock's time. No third-party dependency.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, tzinfo

# Modules that do `from datetime import datetime` and call `datetime.now`.
CLOCK_MODULES = (
    "app.graph.nodes",
    "app.tools.assistant_tools",
    "app.tools.calendar_tools",
    "app.db.models",
    "app.services.calendar_service",
    "app.services.calls",
)


class FrozenClock:
    def __init__(self, start: datetime):
        if start.tzinfo is None:
            raise ValueError("FrozenClock needs a timezone-aware start time")
        self._now_utc = start.astimezone(UTC)

    def now(self, tz: tzinfo | None = None) -> datetime:
        if tz is None:
            # Naive local time, like datetime.now(); the app never relies on it.
            return self._now_utc.astimezone().replace(tzinfo=None)
        return self._now_utc.astimezone(tz)

    def advance(self, seconds: float) -> None:
        self._now_utc += timedelta(seconds=seconds)

    def set(self, when: datetime) -> None:
        self._now_utc = when.astimezone(UTC)

    def datetime_class(self) -> type[datetime]:
        clock = self

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
                return clock.now(tz)

            @classmethod
            def utcnow(cls) -> datetime:  # type: ignore[override]
                return clock.now(UTC).replace(tzinfo=None)

        FrozenDatetime.__name__ = "datetime"
        FrozenDatetime.__qualname__ = "datetime"
        return FrozenDatetime

    @contextmanager
    def patch(self, modules: tuple[str, ...] = CLOCK_MODULES) -> Iterator[FrozenClock]:
        fake = self.datetime_class()
        saved: list[tuple[object, object]] = []
        try:
            for name in modules:
                mod = importlib.import_module(name)
                if hasattr(mod, "datetime"):
                    saved.append((mod, mod.datetime))
                    mod.datetime = fake  # type: ignore[attr-defined]
            yield self
        finally:
            for mod, original in saved:
                mod.datetime = original  # type: ignore[attr-defined]
