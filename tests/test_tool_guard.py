import asyncio
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.graph.nodes import guarded_tool_node
from app.services.booking import BookingResult
from app.tools.assistant_tools import ROLE_TOOLS

CALL = {
    "name": "book_event",
    "id": "t1",
    "args": {
        "start": "2027-01-04T15:00:00",
        "duration_minutes": 30,
        "caller_name": "Riya",
        "purpose": "Interview",
    },
}


def _state(role):
    return {
        "messages": [HumanMessage("book me"), AIMessage(content="", tool_calls=[CALL])],
        "caller_role": role,
        "caller_name": None,
        "call_id": None,
        "chat_summary": "",
    }


def _run(role):
    with (
        patch("app.tools.assistant_tools.SessionLocal"),
        patch("app.tools.assistant_tools.get_owner_calendar"),
        patch("app.tools.assistant_tools.book_now", return_value=BookingResult(True, "booked")) as bn,
    ):
        out = asyncio.run(guarded_tool_node(_state(role), {"configurable": {}}))
    return out["messages"], bn


def test_guard_blocks_book_event_for_unknown():
    msgs, bn = _run("unknown")
    assert isinstance(msgs[0], ToolMessage)
    assert msgs[0].content == "Not permitted for this caller."
    assert msgs[0].tool_call_id == "t1"
    bn.assert_not_called()


def test_guard_allows_book_event_for_known():
    msgs, bn = _run("known")
    bn.assert_called_once()
    assert isinstance(msgs[0], ToolMessage)
    assert "confirmed" in msgs[0].content.lower()


def _names(role):
    return {t.name for t in ROLE_TOOLS[role]}


def test_role_tools_sets():
    assert "book_event" not in _names("unknown")
    assert "request_booking" in _names("unknown")
    assert "request_booking" not in _names("known")
    assert "book_event" in _names("known")
    assert "gcal_cancel_appointment" in _names("owner")
    assert "gcal_cancel_appointment" not in _names("known") | _names("unknown")
