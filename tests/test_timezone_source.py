"""Scheduling, spoken times and the prompt all use OWNER_TIMEZONE."""

from types import SimpleNamespace

from app.config import settings
from app.services.scheduling import prefs_from_settings


def _row(tz):
    return SimpleNamespace(
        timezone=tz,
        work_days="0,1,2,3,4",
        work_start="10:00",
        work_end="19:00",
        default_duration_min=30,
        buffer_min=15,
        max_per_day=5,
    )


def test_prefs_ignore_the_stored_timezone(monkeypatch):
    monkeypatch.setattr(settings, "owner_timezone", "Europe/London")
    assert prefs_from_settings(_row("Asia/Kolkata")).timezone == "Europe/London"


def test_prefs_accept_an_explicit_timezone():
    assert prefs_from_settings(_row("Asia/Kolkata"), timezone="UTC").timezone == "UTC"
