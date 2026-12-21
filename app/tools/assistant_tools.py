"""
assistant_tools.py
Tools the assistant uses on a call, and which caller role may use which.

ROLE_TOOLS is the source of truth for permissions: chat_node binds only these tools,
and guarded_tool_node refuses any other tool call, so a prompt-injected or
hallucinated `book_event` from an unknown caller never executes.
"""

import logging
from datetime import UTC, datetime, timedelta

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool

from app.db.database import SessionLocal
from app.db.models import Call
from app.services.booking import book_now, create_pending, offer_slots
from app.services.calendar_service import CalendarUnavailable, get_owner_calendar
from app.services.telegram import notify_calendar_down, notify_pending
from app.tools.calendar_tools import (
    gcal_cancel_appointment,
    gcal_edit_appointment,
    gcal_list_appointments,
    parse_local_datetime,
    speak_time,
)
from app.tools.owner_tools import OWNER_TOOLS
from app.tools.people_tools import PEOPLE_TOOLS
from app.tools.task_tools import TASK_TOOLS

logger = logging.getLogger(__name__)

CALENDAR_FALLBACK = "I can't reach the calendar right now. I'll take a message and make sure it's passed on."
BAD_TIME = "I couldn't read that time. Pass it in ISO format like 2027-01-04T15:00:00."
BAD_DURATION = "Meetings can be between 15 minutes and 4 hours."
LIMIT_REACHED = (
    "There's already a request waiting for approval from this caller, so I can't add another. "
    "Offer to take a message instead."
)


def _ctx(config: RunnableConfig) -> tuple[int | None, str | None]:
    conf = (config or {}).get("configurable", {})
    return conf.get("call_id"), conf.get("caller_e164")


def _now() -> datetime:
    return datetime.now(UTC)


def _calendar_down() -> str:
    notify_calendar_down()
    return CALENDAR_FALLBACK


def _not_free(db, cal, start: datetime, duration: int) -> str:
    slots = offer_slots(db, cal, _now(), duration, start - timedelta(hours=12), start + timedelta(days=3))
    if not slots:
        return "That time isn't free, and nothing close to it is either. Ask for another day."
    return "That time isn't free. Nearby options: " + "; ".join(speak_time(s[0]) for s in slots) + "."


@tool
def find_free_slots(duration_minutes: int = 30, from_date: str = "", to_date: str = "") -> str:
    """Find up to three free slots in the owner's calendar. Dates are ISO (YYYY-MM-DD), optional."""
    db = SessionLocal()
    try:
        try:
            cal = get_owner_calendar(db)
            start = parse_local_datetime(from_date) if from_date else None
            end = parse_local_datetime(to_date) + timedelta(days=1) if to_date else None
        except CalendarUnavailable:
            return _calendar_down()
        except ValueError:
            return BAD_TIME
        slots = offer_slots(db, cal, _now(), duration_minutes, start, end)
        if slots is None:
            return _calendar_down()
        if not slots:
            return "No free slots in that range."
        return "Free: " + "; ".join(speak_time(s[0]) for s in slots) + "."
    finally:
        db.close()


@tool
def book_event(
    start: str,
    duration_minutes: int,
    caller_name: str,
    purpose: str,
    caller_email: str = "",
    config: RunnableConfig = None,
) -> str:
    """Book a confirmed event directly. Only for approved contacts. `start` is ISO 8601."""
    call_id, _ = _ctx(config)
    try:
        when = parse_local_datetime(start)
    except ValueError:
        return BAD_TIME
    db = SessionLocal()
    try:
        try:
            cal = get_owner_calendar(db)
        except CalendarUnavailable:
            return _calendar_down()
        res = book_now(
            db, cal, call_id, when, duration_minutes, caller_name, purpose, caller_email or None, _now()
        )
        if res.reason == "booked":
            invite = " A calendar invite is on its way." if caller_email else ""
            return f"Confirmed for {speak_time(when)}.{invite}"
        if res.reason == "calendar_unavailable":
            return _calendar_down()
        if res.reason == "bad_duration":
            return BAD_DURATION
        return _not_free(db, cal, when, duration_minutes)
    finally:
        db.close()


@tool
def request_booking(
    start: str,
    duration_minutes: int,
    caller_name: str,
    purpose: str,
    caller_email: str = "",
    config: RunnableConfig = None,
) -> str:
    """Request a slot for a caller who is not an approved contact; the owner approves later."""
    call_id, caller_e164 = _ctx(config)
    try:
        when = parse_local_datetime(start)
    except ValueError:
        return BAD_TIME
    db = SessionLocal()
    try:
        try:
            cal = get_owner_calendar(db)
        except CalendarUnavailable:
            return _calendar_down()
        res = create_pending(
            db,
            cal,
            call_id,
            when,
            duration_minutes,
            caller_name,
            caller_e164,
            purpose,
            caller_email or None,
            _now(),
        )
        if res.reason == "pending":
            notify_pending(res.pending_id)
            how = "by calendar invite" if caller_email else "once approved"
            return f"Requested {speak_time(when)}. It needs the owner to approve; they'll be confirmed {how}."
        if res.reason == "calendar_unavailable":
            return _calendar_down()
        if res.reason == "bad_duration":
            return BAD_DURATION
        if res.reason == "limit_reached":
            return LIMIT_REACHED
        return _not_free(db, cal, when, duration_minutes)
    finally:
        db.close()


@tool
def take_message(
    caller_name: str, message: str, callback_requested: bool = False, config: RunnableConfig = None
) -> str:
    """Record a message for the owner."""
    call_id, _ = _ctx(config)
    db = SessionLocal()
    try:
        call = db.get(Call, call_id) if call_id is not None else None
        if call is not None:
            call.message = f"{caller_name}: {message}"
            call.callback_requested = callback_requested
            if call.outcome == "no_action":
                call.outcome = "message"
            db.commit()
    finally:
        db.close()
    return "Message noted. It will be passed on."


_CALLER_TOOLS = [find_free_slots, take_message]
ROLE_TOOLS: dict[str, list[BaseTool]] = {
    "unknown": [*_CALLER_TOOLS, request_booking],
    "known": [*_CALLER_TOOLS, book_event],
    "owner": [
        *_CALLER_TOOLS,
        book_event,
        gcal_list_appointments,
        gcal_edit_appointment,
        gcal_cancel_appointment,
        *OWNER_TOOLS,
        *TASK_TOOLS,
        *PEOPLE_TOOLS,
    ],
}
ALL_TOOLS: dict[str, BaseTool] = {t.name: t for tools in ROLE_TOOLS.values() for t in tools}
