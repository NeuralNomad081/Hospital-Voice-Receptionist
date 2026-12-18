from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.services.scheduling import SchedulingPrefs, free_slots, is_free

IST = ZoneInfo("Asia/Kolkata")
PREFS = SchedulingPrefs(
    timezone="Asia/Kolkata",
    work_days=frozenset({0, 1, 2, 3, 4}),
    work_start=time(10, 0),
    work_end=time(19, 0),
    default_duration_min=30,
    buffer_min=15,
    max_per_day=5,
)
MON = datetime(2027, 1, 4, tzinfo=IST)  # a Monday
NOW = MON.replace(hour=8)


def at(day: datetime, h: int, m: int = 0) -> datetime:
    return day.replace(hour=h, minute=m)


def week():
    return MON, MON + timedelta(days=7)


def test_first_slot_is_10am():
    slots = free_slots([], PREFS, 30, *week(), now=NOW)
    assert slots[0] == (at(MON, 10), at(MON, 10, 30))


def test_no_weekend():
    sat = MON + timedelta(days=5)
    assert free_slots([], PREFS, 30, sat, sat + timedelta(days=2), now=NOW) == []


def test_last_slot_ends_by_7pm():
    monday = [s for s in free_slots([], PREFS, 30, *week(), now=NOW) if s[0].date() == MON.date()]
    assert monday[-1] == (at(MON, 18, 30), at(MON, 19))


def test_buffer_respected():
    busy = [(at(MON, 11), at(MON, 12))]
    starts = {s[0] for s in free_slots(busy, PREFS, 30, *week(), now=NOW)}
    assert at(MON, 10) in starts
    assert at(MON, 10, 30) not in starts
    assert at(MON, 11, 30) not in starts
    assert at(MON, 12) not in starts
    assert at(MON, 12, 30) in starts


def test_lead_time():
    slots = free_slots([], PREFS, 30, *week(), now=at(MON, 13, 10))
    assert slots[0][0] == at(MON, 14, 30)


def test_max_per_day():
    busy = [(at(MON, h), at(MON, h, 15)) for h in (11, 13, 15, 16, 17)]
    slots = free_slots(busy, PREFS, 30, *week(), now=NOW)
    assert all(s[0].date() != MON.date() for s in slots)
    assert slots[0][0] == at(MON + timedelta(days=1), 10)


def test_busy_in_utc_is_compared_correctly():
    utc_busy = (at(MON, 10).astimezone(ZoneInfo("UTC")), at(MON, 10, 30).astimezone(ZoneInfo("UTC")))
    slots = free_slots([utc_busy], PREFS, 30, *week(), now=NOW)
    assert slots[0][0] == at(MON, 11)


def test_is_free_rejects_past_and_off_hours():
    sun = MON - timedelta(days=1)
    assert is_free([], PREFS, at(MON, 9), 30, NOW) is False
    assert is_free([], PREFS, at(sun, 11), 30, NOW) is False
    assert is_free([], PREFS, at(MON, 10), 30, at(MON, 12)) is False
    assert is_free([], PREFS, at(MON, 15), 30, NOW) is True


def test_is_free_off_grid_start_rejected():
    assert is_free([], PREFS, at(MON, 15, 10), 30, NOW) is False
