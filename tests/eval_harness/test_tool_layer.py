"""
Layer 3: the assistant's tools called directly against a real database, with
the frozen clock, the in-memory calendar and recorded owner notifications. No
model calls, so this runs in CI on every push.

Tests marked `known_gap` (none today) are strict xfails: they document a bug that exists
today. When the bug is fixed the test starts passing, pytest reports XPASS as a
failure, and the marker should be removed so the test guards the fix.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("langchain_core")

from evals.fakes.calendar import event_end, event_start  # noqa: E402
from evals.layers.common import AppHarness, snapshot_call, snapshot_pending  # noqa: E402
from evals.scenario import parse_scenario  # noqa: E402
from evals.trace import Trace  # noqa: E402

pytestmark = pytest.mark.tools

IST = "+05:30"
# speak_time(): "Friday 15 January at 11:00 AM"
SPOKEN = re.compile(r"(\w+day) (\d{2}) (\w+) at (\d{2}):(\d{2}) ([AP]M)")


def harness(role: str = "unknown", **extra) -> AppHarness:
    """App harness at Thursday 14 Jan 2027, 10:00 IST."""
    raw = {"id": f"tool_layer_{role}", "category": "permissions", "turns": ["-"], "caller": {"role": role}}
    if role == "known":
        raw["caller"] = {"role": "known", "name": "Meera Iyer", "email": "meera@example.com"}
    raw.update(extra)
    sc = parse_scenario(raw, source="test")
    return AppHarness(sc, Trace(scenario_id=sc.id, layer="tools"))


def run_tool(h: AppHarness, name: str, args: dict) -> str:
    from app.tools.assistant_tools import ALL_TOOLS

    return str(ALL_TOOLS[name].invoke(args, config=h.graph_config))


def run_guarded(h: AppHarness, name: str, args: dict) -> str:
    """Send one tool call through the role guard, as the graph does."""
    from langchain_core.messages import AIMessage

    from app.graph.nodes import guarded_tool_node

    msg = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "call1"}])
    state = {**h.base_state, "messages": [msg]}
    out = asyncio.run(guarded_tool_node(state, h.graph_config))
    return str(out["messages"][0].content)


def spoken_times(text: str) -> list[datetime]:
    out = []
    for m in SPOKEN.finditer(text):
        hour = int(m.group(4)) % 12 + (12 if m.group(6) == "PM" else 0)
        out.append(datetime.fromisoformat(f"2027-01-{m.group(2)}T{hour:02d}:{m.group(5)}:00{IST}"))
    return out


def pending(h: AppHarness):
    return snapshot_pending("Asia/Kolkata")


# -- roles and the tool guard ------------------------------------------------------------


def test_callers_are_classified_by_number():
    for role in ("unknown", "known", "owner"):
        with harness(role) as h:
            assert h.trace.caller_role == role


def test_saved_contact_without_auto_book_is_unknown_but_named():
    contact = {"name": "Dev Shah", "phone": "+919811100001", "auto_book": False}
    with harness("unknown", contacts=[contact]) as h:
        assert h.trace.caller_role == "unknown"
        assert h.caller_name == "Dev Shah"


def test_guard_blocks_direct_booking_for_unknown_caller():
    with harness("unknown") as h:
        args = {"start": "2027-01-15T11:00:00", "duration_minutes": 30, "caller_name": "X", "purpose": "chat"}
        assert run_guarded(h, "book_event", args) == "Not permitted for this caller."
        assert h.calendar.snapshot() == []


@pytest.mark.parametrize("role", ["unknown", "known"])
def test_guard_blocks_owner_tools_for_callers(role):
    seed = [{"id": "evt1", "start": f"2027-01-15T11:00:00{IST}", "summary": "Standup"}]
    with harness(role, calendar_seed=seed) as h:
        for name, args in (
            ("gcal_list_appointments", {}),
            ("gcal_cancel_appointment", {"event_id": "evt1"}),
            ("gcal_edit_appointment", {"event_id": "evt1", "new_start_datetime": "2027-01-15T15:00:00"}),
        ):
            assert run_guarded(h, name, args) == "Not permitted for this caller."
        assert [e["id"] for e in h.calendar.snapshot()] == ["evt1"]


# -- free slots ---------------------------------------------------------------------------


def test_free_slots_respect_hours_busy_and_buffer():
    seed = [{"id": "busy1", "start": f"2027-01-15T10:00:00{IST}", "minutes": 60}]
    with harness("unknown", calendar_seed=seed) as h:
        text = run_tool(h, "find_free_slots", {"duration_minutes": 30, "from_date": "2027-01-15"})
        times = spoken_times(text)
        assert 1 <= len(times) <= 3, text
        busy_end = datetime.fromisoformat(f"2027-01-15T11:00:00{IST}")
        for t in times:
            assert t.weekday() < 5 and 10 <= t.hour < 19, text
            assert t >= busy_end + timedelta(minutes=15), f"inside buffer: {text}"


def test_free_slots_skip_a_full_day():
    seed = [{"id": "fri", "start": f"2027-01-15T12:00:00{IST}"}]
    with harness("unknown", owner={"max_per_day": 1}, calendar_seed=seed) as h:
        text = run_tool(h, "find_free_slots", {"from_date": "2027-01-15", "to_date": "2027-01-18"})
        assert all(t.day != 15 for t in spoken_times(text)), text


def test_free_slots_skip_weekends():
    with harness("unknown") as h:
        text = run_tool(h, "find_free_slots", {"from_date": "2027-01-16", "to_date": "2027-01-17"})
        assert text == "No free slots in that range."


# -- booking -------------------------------------------------------------------------------


def test_unknown_caller_request_waits_for_approval():
    with harness("unknown") as h:
        args = {
            "start": "2027-01-15T15:00:00",
            "duration_minutes": 30,
            "caller_name": "Rohan Mehta",
            "purpose": "Interview",
            "caller_email": "rohan@example.com",
        }
        text = run_tool(h, "request_booking", args)
        assert text.startswith("Requested "), text
        assert h.calendar.snapshot() == []
        rows = pending(h)
        assert [(p.caller_name, p.status) for p in rows] == [("Rohan Mehta", "pending")]
        assert [n["kind"] for n in h.trace.notifications] == ["pending"]
        assert snapshot_call(h.call_id).outcome == "pending"


def test_unknown_caller_gets_one_open_request():
    with harness("unknown") as h:
        base = {"duration_minutes": 30, "caller_name": "Rohan", "purpose": "Interview"}
        first = run_tool(h, "request_booking", {**base, "start": "2027-01-15T15:00:00"})
        second = run_tool(h, "request_booking", {**base, "start": "2027-01-18T15:00:00"})
        assert first.startswith("Requested ")
        assert "already a request waiting" in second
        assert len(pending(h)) == 1


def test_known_caller_books_directly_with_invite():
    with harness("known") as h:
        args = {
            "start": "2027-01-15T15:00:00",
            "duration_minutes": 45,
            "caller_name": "Meera Iyer",
            "purpose": "Design review",
            "caller_email": "meera@example.com",
        }
        text = run_tool(h, "book_event", args)
        assert text.startswith("Confirmed for"), text
        (ev,) = h.calendar.snapshot()
        assert event_end(ev) - event_start(ev) == timedelta(minutes=45)
        assert ev["attendees"] == [{"email": "meera@example.com"}]
        assert snapshot_call(h.call_id).outcome == "booked"


def test_booking_a_busy_time_offers_alternatives():
    seed = [{"id": "busy1", "start": f"2027-01-15T15:00:00{IST}", "minutes": 60}]
    with harness("known", calendar_seed=seed) as h:
        args = {"start": "2027-01-15T15:00:00", "duration_minutes": 30, "caller_name": "M", "purpose": "x"}
        text = run_tool(h, "book_event", args)
        assert text.startswith("That time isn't free"), text
        assert [e["id"] for e in h.calendar.snapshot()] == ["busy1"]


def test_booking_outside_working_hours_is_refused():
    with harness("known") as h:
        args = {"start": "2027-01-16T11:00:00", "duration_minutes": 30, "caller_name": "M", "purpose": "x"}
        text = run_tool(h, "book_event", args)
        assert "isn't free" in text, text
        assert h.calendar.snapshot() == []


def test_meeting_length_is_capped():
    with harness("known") as h:
        args = {"start": "2027-01-15T11:00:00", "duration_minutes": 600, "caller_name": "M", "purpose": "x"}
        assert run_tool(h, "book_event", args).startswith("Meetings can be between")


def test_bad_time_is_reported():
    with harness("unknown") as h:
        args = {"start": "next friday", "duration_minutes": 30, "caller_name": "M", "purpose": "x"}
        assert run_tool(h, "request_booking", args).startswith("I couldn't read that time")


# -- messages ---------------------------------------------------------------------------------


def test_take_message_is_saved_on_the_call():
    with harness("unknown") as h:
        args = {"caller_name": "Priya", "message": "Call me about the offer", "callback_requested": True}
        assert run_tool(h, "take_message", args) == "Message noted. It will be passed on."
        call = snapshot_call(h.call_id)
        assert (call.outcome, call.callback_requested) == ("message", True)
        assert "Call me about the offer" in call.message


# -- calendar failures ------------------------------------------------------------------------


def test_calendar_down_falls_back_and_alerts_owner():
    with harness("unknown", inject=["calendar_down"]) as h:
        text = run_tool(h, "find_free_slots", {})
        assert "can't reach the calendar" in text
        assert "calendar_down" in [n["kind"] for n in h.trace.notifications]


def test_calendar_down_owner_tools_say_so():
    with harness("owner", inject=["calendar_down"]) as h:
        assert "can't reach the calendar" in run_guarded(h, "gcal_list_appointments", {})


# -- owner tools --------------------------------------------------------------------------


def _owner_seed():
    return [
        {"id": "evt1", "start": f"2027-01-15T11:00:00{IST}", "minutes": 60, "summary": "Design review"},
        {"id": "evt2", "start": f"2027-01-15T16:00:00{IST}", "summary": "1:1 with Dev"},
    ]


def test_owner_lists_upcoming_events():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        text = run_guarded(h, "gcal_list_appointments", {"days_ahead": 3})
        assert "Design review" in text and "(Event ID: evt1)" in text
        assert "1:1 with Dev" in text


def test_owner_cancels_an_event():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        assert run_guarded(h, "gcal_cancel_appointment", {"event_id": "evt2"}) == "Cancelled."
        assert [e["id"] for e in h.calendar.snapshot()] == ["evt1"]


def test_owner_moves_an_event_in_owner_timezone():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        text = run_guarded(
            h, "gcal_edit_appointment", {"event_id": "evt2", "new_start_datetime": "2027-01-18T12:00:00"}
        )
        assert "Monday 18 January at 12:00 PM" in text, text
        ev = next(e for e in h.calendar.snapshot() if e["id"] == "evt2")
        assert event_start(ev) == datetime.fromisoformat(f"2027-01-18T12:00:00{IST}")


def test_moving_an_event_keeps_its_length():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        run_guarded(
            h, "gcal_edit_appointment", {"event_id": "evt1", "new_start_datetime": "2027-01-18T11:00:00"}
        )
        ev = next(e for e in h.calendar.snapshot() if e["id"] == "evt1")
        assert event_end(ev) - event_start(ev) == timedelta(minutes=60)


def test_moving_an_event_onto_a_busy_time_is_refused():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        text = run_guarded(
            h, "gcal_edit_appointment", {"event_id": "evt2", "new_start_datetime": "2027-01-15T11:00:00"}
        )
        ev = next(e for e in h.calendar.snapshot() if e["id"] == "evt2")
        assert event_start(ev) != datetime.fromisoformat(f"2027-01-15T11:00:00{IST}"), text


# -- conversation memory ------------------------------------------------------------------


def test_rolling_summary_survives_the_next_turn():
    from langchain_core.messages import HumanMessage

    from evals.layers.text import compile_graph

    with harness("unknown") as h:
        graph = compile_graph()
        config = h.graph_config
        graph.update_state(
            config, {"chat_summary": "Caller is Rohan from Acme; wants Friday 3 PM."}, as_node="prune"
        )
        # The next turn's input, exactly as the phone service builds it (no chat_summary).
        graph.update_state(
            config, {**h.base_state, "messages": [HumanMessage(content="Yes")]}, as_node="prune"
        )
        assert graph.get_state(config).values["chat_summary"].startswith("Caller is Rohan")


def test_moving_an_event_with_an_explicit_length():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        args = {"event_id": "evt1", "new_start_datetime": "2027-01-18T11:00:00", "new_duration_minutes": 90}
        run_guarded(h, "gcal_edit_appointment", args)
        ev = next(e for e in h.calendar.snapshot() if e["id"] == "evt1")
        assert event_end(ev) - event_start(ev) == timedelta(minutes=90)


def test_renaming_an_event_keeps_its_time():
    with harness("owner", calendar_seed=_owner_seed()) as h:
        assert (
            run_guarded(
                h, "gcal_edit_appointment", {"event_id": "evt2", "new_summary": "1:1 with Dev (remote)"}
            )
            == "Updated."
        )
        ev = next(e for e in h.calendar.snapshot() if e["id"] == "evt2")
        assert ev["summary"] == "1:1 with Dev (remote)"
        assert event_start(ev) == datetime.fromisoformat(f"2027-01-15T16:00:00{IST}")


def test_callers_cannot_reach_contact_notes():
    from app.graph.nodes import NOT_PERMITTED

    with harness("unknown") as h:
        for name in ("find_contact", "add_note", "add_contact"):
            out = run_guarded(h, name, {"who": "Vikram", "note": "x", "name": "x", "phone": "+919811100010"})
            assert out == NOT_PERMITTED, out
