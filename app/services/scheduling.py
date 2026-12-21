"""
scheduling.py
Pure free-slot computation. No I/O: busy intervals come in, slots come out.

Rules (all evaluated in the owner's timezone):
  - candidates start on a `grid_min` grid and fit fully inside working hours on a work day
  - start >= now + lead_min
  - no overlap with any busy interval widened by `buffer_min` on both sides
  - a day that already has `max_per_day` busy intervals offers nothing
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config import settings

Interval = tuple[datetime, datetime]


@dataclass(frozen=True)
class SchedulingPrefs:
    timezone: str
    work_days: frozenset[int]  # 0 = Monday
    work_start: time
    work_end: time
    default_duration_min: int
    buffer_min: int
    max_per_day: int
    grid_min: int = 30
    lead_min: int = 60


def prefs_from_settings(row, timezone: str | None = None) -> SchedulingPrefs:
    """Build prefs from an OwnerSettings row. The timezone comes from OWNER_TIMEZONE, the same
    one the prompt and spoken times use, so the stored column can't drift from them."""
    if timezone is None:
        timezone = settings.owner_timezone
    return SchedulingPrefs(
        timezone=timezone,
        work_days=frozenset(int(d) for d in row.work_days.split(",") if d.strip()),
        work_start=time.fromisoformat(row.work_start),
        work_end=time.fromisoformat(row.work_end),
        default_duration_min=row.default_duration_min,
        buffer_min=row.buffer_min,
        max_per_day=row.max_per_day,
    )


def _overlaps(a: Interval, b: Interval) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _day_slots(
    day: date, busy: list[Interval], prefs: SchedulingPrefs, duration: timedelta, earliest: datetime
) -> list[Interval]:
    tz = ZoneInfo(prefs.timezone)
    if day.weekday() not in prefs.work_days:
        return []
    day_busy = [b for b in busy if b[0].astimezone(tz).date() == day]
    if len(day_busy) >= prefs.max_per_day:
        return []
    buffer = timedelta(minutes=prefs.buffer_min)
    blocked = [(b[0] - buffer, b[1] + buffer) for b in busy]
    start = datetime.combine(day, prefs.work_start, tzinfo=tz)
    end_of_day = datetime.combine(day, prefs.work_end, tzinfo=tz)
    step = timedelta(minutes=prefs.grid_min)
    out: list[Interval] = []
    while start + duration <= end_of_day:
        cand = (start, start + duration)
        if start >= earliest and not any(_overlaps(cand, b) for b in blocked):
            out.append(cand)
        start += step
    return out


def free_slots(
    busy: list[Interval],
    prefs: SchedulingPrefs,
    duration_min: int,
    window_start: datetime,
    window_end: datetime,
    *,
    now: datetime,
) -> list[Interval]:
    tz = ZoneInfo(prefs.timezone)
    duration = timedelta(minutes=duration_min)
    earliest = max(now + timedelta(minutes=prefs.lead_min), window_start)
    day = window_start.astimezone(tz).date()
    last = window_end.astimezone(tz).date()
    out: list[Interval] = []
    while day <= last:
        out.extend(s for s in _day_slots(day, busy, prefs, duration, earliest) if s[1] <= window_end)
        day += timedelta(days=1)
    return out


def is_free(
    busy: list[Interval], prefs: SchedulingPrefs, start: datetime, duration_min: int, now: datetime
) -> bool:
    tz = ZoneInfo(prefs.timezone)
    local = start.astimezone(tz)
    day_start = datetime.combine(local.date(), time(0), tzinfo=tz)
    slots = free_slots(busy, prefs, duration_min, day_start, day_start + timedelta(days=1), now=now)
    return any(s[0] == start for s in slots)
