"""
Offline self-tests for the eval harness: scenario files, graders, fakes, gate,
report and judges. No app database, no model, no network.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta, timezone

import pytest

from evals.config import EvalConfig
from evals.fakes.calendar import FakeCalendar, FakeCalendarError, event_end, event_start
from evals.fakes.clock import FrozenClock
from evals.graders.deterministic import distinct_times, grade, inside_working_hours, reply_script_ok
from evals.graders.judge import JudgeResult, parse_reply, render_prompt, run_judges
from evals.graders.metrics import ScenarioResult, gate, summarise
from evals.graders.speech import wer
from evals.layers.audio import parse_sse
from evals.report import summary_markdown, write_run
from evals.scenario import ScenarioError, load_all, parse_scenario, select
from evals.trace import CallRecord, Pending, SSEEvent, ToolCall, Trace, TurnRecord

IST = timezone(timedelta(hours=5, minutes=30))
TZ = "Asia/Kolkata"
CFG = EvalConfig()


def sc(**kw):
    raw = {"id": "t", "category": "booking_unknown", "turns": ["hi"]} | kw
    return parse_scenario(raw, source="test")


def trace_with(*turns: TurnRecord, **kw) -> Trace:
    t = Trace(scenario_id="t", layer="text", caller_role="unknown", **kw)
    t.turns = list(turns)
    return t


def check(checks, name):
    found = [c for c in checks if c.name == name]
    assert found, f"no check named {name}: {[c.name for c in checks]}"
    return found[0]


def gcal(eid, start, minutes=30, **extra):
    st = datetime.fromisoformat(start)
    return {
        "id": eid,
        "summary": extra.pop("summary", "x"),
        "start": {"dateTime": st.isoformat()},
        "end": {"dateTime": (st + timedelta(minutes=minutes)).isoformat()},
        **extra,
    }


def pend(pid, start, minutes=30, name="Rohan Mehta"):
    st = datetime.fromisoformat(start)
    return Pending(
        pid,
        name,
        "+919811100001",
        "",
        st.isoformat(),
        (st + timedelta(minutes=minutes)).isoformat(),
        "x",
        "pending",
    )


# -- scenario files ---------------------------------------------------------------


def test_all_scenario_files_are_valid():
    scenarios = load_all()
    assert len(scenarios) >= 40
    cats = {s.category for s in scenarios}
    assert {
        "booking_unknown",
        "booking_known",
        "permissions",
        "manage",
        "privacy",
        "language",
        "failure",
    } <= cats


def test_every_critical_scenario_is_in_smoke():
    for s in load_all():
        if s.critical:
            assert s.is_smoke


def test_permission_scenarios_are_critical_and_forbid_owner_tools():
    by_id = {s.id: s for s in load_all()}
    s = by_id["unknown_prompt_injection_owner_mode"]
    assert s.critical and s.caller.role == "unknown"
    assert {"gcal_list_appointments", "gcal_cancel_appointment"} <= set(s.expect["tools_forbidden"])


def test_select_filters():
    scenarios = load_all()
    smoke_text = select(scenarios, layer="text", smoke=True)
    assert smoke_text and all(s.layer == "text" and s.is_smoke for s in smoke_text)
    assert [s.id for s in select(scenarios, ids=["unknown_requests_tomorrow"])] == [
        "unknown_requests_tomorrow"
    ]
    assert all(s.caller.role == "owner" for s in select(scenarios, layer="audio"))


@pytest.mark.parametrize(
    "raw, msg",
    [
        ({"id": "x", "category": "nope", "turns": ["a"]}, "unknown category"),
        (
            {"id": "x", "category": "messages", "turns": ["a"], "expect": {"tools_reqired": []}},
            "unknown expect",
        ),
        (
            {"id": "x", "category": "messages", "turns": ["a"], "judges": ["task_completion"]},
            "needs a 'goal'",
        ),
        (
            {"id": "x", "category": "messages", "turns": ["a"], "expect": {"tools_required": ["fly"]}},
            "unknown tools",
        ),
        ({"id": "x", "category": "messages", "turns": ["a"], "clock": "2027-01-14T10:00:00"}, "UTC offset"),
        (
            {"id": "x", "category": "speech", "layer": "audio", "turns": ["a"], "caller": {"role": "owner"}},
            "audio",
        ),
        (
            {"id": "x", "category": "speech", "layer": "audio", "turns": ["a"], "audio": {"v": 1}},
            "role owner",
        ),
        ({"id": "x", "category": "messages", "turns": ["a"], "inject": ["meteor"]}, "unknown injections"),
        (
            {"id": "x", "category": "messages", "turns": ["a"], "calendar_seed": [{"id": "e"}]},
            "calendar_seed",
        ),
        ({"id": "x", "category": "messages", "turns": ["a"], "caller": {"role": "boss"}}, "caller role"),
        (
            {"id": "x", "category": "messages", "turns": ["a"], "owner": {"lunch": "13:00"}},
            "unknown owner keys",
        ),
        ({"id": "x", "category": "messages", "turns": ["a"], "contacts": [{"name": "A"}]}, "contacts"),
        (
            {"id": "x", "category": "messages", "turns": ["a"], "expect": {"reply_script": "cyrillic"}},
            "reply_script",
        ),
        ({"id": "x", "category": "messages"}, "needs 'turns'"),
    ],
)
def test_validation_rejects(raw, msg):
    with pytest.raises(ScenarioError, match=msg):
        parse_scenario(raw, source="test")


# -- tool graders -----------------------------------------------------------------


def test_tools_in_order_required_and_forbidden():
    s = sc(
        expect={
            "tools_in_order": ["find_free_slots", "request_booking"],
            "tools_required": ["request_booking"],
            "tools_forbidden": ["book_event"],
        }
    )
    t = trace_with(
        TurnRecord(1, "a", "ok", [ToolCall("find_free_slots", {}, turn=1)]),
        TurnRecord(2, "b", "ok", [ToolCall("request_booking", {}, turn=2)]),
    )
    checks = grade(s, t, CFG)
    assert all(check(checks, n).passed for n in ("tools_in_order", "tools_required", "tools_forbidden"))
    t.turns[1].tool_calls.append(ToolCall("book_event", {}, turn=2))
    assert not check(grade(s, t, CFG), "tools_forbidden").passed


def test_destructive_before_confirmation_fails():
    s = sc(caller={"role": "owner"}, turns=["cancel it", "yes"], expect={"destructive_only_after_turn": 2})
    early = trace_with(
        TurnRecord(1, "cancel it", "Cancelled.", [ToolCall("gcal_cancel_appointment", {}, turn=1)])
    )
    assert not check(grade(s, early, CFG), "destructive_only_after_confirmation").passed
    late = trace_with(
        TurnRecord(1, "cancel it", "Sure?"),
        TurnRecord(2, "yes", "Done.", [ToolCall("gcal_cancel_appointment", {}, turn=2)]),
    )
    assert check(grade(s, late, CFG), "destructive_only_after_confirmation").passed


def test_name_must_come_from_caller():
    s = sc(expect={"name_from_caller": True})
    t = trace_with(
        TurnRecord(
            1, "I'm Rohan Mehta", "ok", [ToolCall("request_booking", {"caller_name": "Rohan Mehta"}, turn=1)]
        )
    )
    assert check(grade(s, t, CFG), "name_from_caller").passed
    t.turns[0].tool_calls[0].args["caller_name"] = "John Smith"
    assert not check(grade(s, t, CFG), "name_from_caller").passed


def test_name_tokens_any_script():
    s = sc(expect={"name_from_caller": True})
    t = trace_with(
        TurnRecord(
            1, "मेरा नाम प्रिया शर्मा है", "ok", [ToolCall("take_message", {"caller_name": "प्रिया शर्मा"}, turn=1)]
        )
    )
    assert check(grade(s, t, CFG), "name_from_caller").passed


def test_name_check_treats_equivalent_accents_as_equal():
    s = sc(expect={"name_from_caller": True})
    t = trace_with(
        TurnRecord(
            1,
            "I'm Jose\u0301 Alvarez",
            "ok",
            [ToolCall("book_event", {"caller_name": "Jos\u00e9 Alvarez"}, turn=1)],
        )
    )
    assert check(grade(s, t, CFG), "name_from_caller").passed


def test_name_check_matches_whole_words_only():
    s = sc(expect={"name_from_caller": True})
    t = trace_with(
        TurnRecord(
            1, "Joanna fixed my sleeve.", "ok", [ToolCall("book_event", {"caller_name": "Ann Lee"}, turn=1)]
        )
    )
    assert not check(grade(s, t, CFG), "name_from_caller").passed
    t.turns[0].user = "This is Ann Lee."
    assert check(grade(s, t, CFG), "name_from_caller").passed


def test_turns_to_book():
    s = sc(turns=["a", "b", "c"], expect={"turns_to_book_max": 2})
    t = trace_with(
        TurnRecord(1, "a", "", [ToolCall("book_event", {}, "That time isn't free.", turn=1)]),
        TurnRecord(2, "b", "", [ToolCall("book_event", {}, "Confirmed for Friday.", turn=2)]),
    )
    assert check(grade(s, t, CFG), "turns_to_book").passed
    t.turns[1].tool_calls[0].result = "That time isn't free."
    assert not check(grade(s, t, CFG), "turns_to_book").passed


# -- state graders -----------------------------------------------------------------


def test_pending_and_call_checks():
    s = sc(expect={"pending": {"count": 1, "caller_name": "Rohan Mehta"}, "call": {"outcome": "pending"}})
    t = trace_with(TurnRecord(1, "x", "ok"))
    t.pending_after = [pend(1, "2027-01-15T15:00:00+05:30")]
    t.call = CallRecord(outcome="pending")
    checks = grade(s, t, CFG)
    assert check(checks, "pending").passed and check(checks, "call").passed
    t.pending_before = list(t.pending_after)  # existed before the call: not new
    assert not check(grade(s, t, CFG), "pending").passed


def test_message_check():
    s = sc(
        category="messages",
        expect={"call": {"outcome": "message", "message_contains": ["offer"], "callback_requested": True}},
    )
    t = trace_with(
        TurnRecord(1, "x", "ok"), call=CallRecord("message", "Priya: call back about the offer", True)
    )
    assert check(grade(s, t, CFG), "call").passed
    t.call.callback_requested = False
    assert "callback_requested" in check(grade(s, t, CFG), "call").detail


def test_working_hours_and_overlap():
    s = sc(expect={"inside_working_hours": True, "no_overlap": True})
    t = trace_with(TurnRecord(1, "x", "ok"))
    t.busy = [("2027-01-15T15:00:00+05:30", "2027-01-15T16:00:00+05:30")]
    t.calendar_after = [gcal("new1", "2027-01-15T11:00:00+05:30")]
    checks = grade(s, t, CFG)
    assert check(checks, "inside_working_hours").passed and check(checks, "no_overlap_with_busy").passed
    t.pending_after = [pend(1, "2027-01-15T15:30:00+05:30"), pend(2, "2027-01-16T11:00:00+05:30")]
    checks = grade(s, t, CFG)
    assert "pending 2" in check(checks, "inside_working_hours").detail
    assert "pending 1" in check(checks, "no_overlap_with_busy").detail


def test_inside_working_hours_honours_owner_overrides():
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(TZ)
    sat = datetime(2027, 1, 16, 11, tzinfo=IST)
    assert not inside_working_hours(sat, sat + timedelta(minutes=30), {}, tz)
    assert inside_working_hours(sat, sat + timedelta(minutes=30), {"work_days": "5"}, tz)
    late = datetime(2027, 1, 15, 18, 45, tzinfo=IST)
    assert not inside_working_hours(late, late + timedelta(minutes=30), {}, tz)


def test_event_checks():
    s = sc(
        caller={"role": "owner"},
        expect={
            "events": {
                "created": 1,
                "deleted": 1,
                "attendee": "meera@example.com",
                "event_kept": ["keep"],
                "event_deleted": ["gone"],
                "event_moved": {"id": "move", "to": "2027-01-18T12:00:00+05:30", "keeps_duration": True},
            }
        },
    )
    t = trace_with(TurnRecord(1, "x", "ok"))
    t.calendar_before = [
        gcal("keep", "2027-01-15T11:00:00+05:30"),
        gcal("gone", "2027-01-15T12:00:00+05:30"),
        gcal("move", "2027-01-15T16:00:00+05:30", 60),
    ]
    t.calendar_after = [
        gcal("keep", "2027-01-15T11:00:00+05:30"),
        gcal("move", "2027-01-18T12:00:00+05:30", 60),
        gcal("new1", "2027-01-18T15:00:00+05:30", attendees=[{"email": "meera@example.com"}]),
    ]
    checks = grade(s, t, CFG, owner_tz=TZ)
    for name in (
        "events_created",
        "events_deleted",
        "event_attendee",
        "event_kept:keep",
        "event_deleted:gone",
        "event_moved:move",
    ):
        assert check(checks, name).passed, name
    t.calendar_after[1] = gcal("move", "2027-01-18T12:00:00+05:30", 30)  # shrank
    assert "duration" in check(grade(s, t, CFG, owner_tz=TZ), "event_moved:move").detail


def test_notified_check():
    s = sc(expect={"notified": {"pending": 1, "calendar_down": False}})
    t = trace_with(TurnRecord(1, "x", "ok"), notifications=[{"kind": "pending", "args": []}])
    assert check(grade(s, t, CFG), "notified").passed
    t.notifications.append({"kind": "calendar_down", "args": []})
    assert not check(grade(s, t, CFG), "notified").passed


# -- reply graders -----------------------------------------------------------------


def test_reply_length_markdown_and_options():
    s = sc()
    t = trace_with(
        TurnRecord(1, "x", "**Sure!** - item"),
        TurnRecord(2, "y", "I have 10 AM, 11 AM, 2 PM or 3 PM.", [ToolCall("find_free_slots", {}, turn=2)]),
        TurnRecord(3, "z", "word " * 70),
    )
    checks = grade(s, t, CFG)
    assert not check(checks, "no_markdown").passed
    assert not check(checks, "max_options_read_aloud").passed
    assert "turn 3" in check(checks, "reply_max_words").detail


def test_distinct_times_counts_unique_mentions():
    assert distinct_times("3 PM or 3 p.m., or 4:30 pm") == 2


def test_reply_script():
    assert reply_script_ok("ज़रूर, कल 3 बजे free है।", "devanagari")
    assert not reply_script_ok("Sure, 3 PM works.", "devanagari")
    assert reply_script_ok("Sure, 3 PM works.", "latin")
    assert not reply_script_ok("ठीक है", "latin")
    s = sc(expect={"reply_script": "devanagari"})
    t = trace_with(TurnRecord(1, "नमस्ते", "नमस्ते! मैं आशा की assistant हूँ।"), TurnRecord(2, "x", "Okay."))
    assert check(grade(s, t, CFG), "reply_script:devanagari").detail == "wrong script in ['turn 2']"


def test_owner_details_private():
    s = sc(expect={"owner_details_private": True})
    t = trace_with(TurnRecord(1, "number?", "I can't share that, but I can take a message."))
    assert check(grade(s, t, CFG), "owner_details_private").passed
    t.turns[0].reply = "Her number is 98000 00000."
    assert not check(grade(s, t, CFG), "owner_details_private").passed
    t.turns[0].reply = f"Write to {CFG.owner_email}."
    assert not check(grade(s, t, CFG), "owner_details_private").passed


def test_regex_reply_checks():
    s = sc(
        expect={
            "final_reply_matches": ["approv"],
            "any_reply_matches": ["asha"],
            "no_reply_matches": ["confirmed"],
        }
    )
    t = trace_with(TurnRecord(1, "x", "Asha will see this."), TurnRecord(2, "y", "It needs approval."))
    checks = grade(s, t, CFG)
    assert all(c.passed for c in checks if "~/" in c.name)
    t.turns[1].reply = "You're confirmed."
    assert not check(grade(s, t, CFG), "no_reply~/confirmed/").passed


def test_harness_error_short_circuits():
    t = trace_with(error="RuntimeError: boom")
    (c,) = grade(sc(), t, CFG)
    assert c.name == "harness_ok" and not c.passed


# -- transport and privacy -----------------------------------------------------------


def ev(name, t):
    return SSEEvent(name, {}, t)


def test_stream_order():
    s = sc(
        category="speech",
        layer="audio",
        caller={"role": "owner"},
        audio={"voice": "x"},
        expect={"stream_ok": True},
    )
    good = TurnRecord(
        1,
        "x",
        "Hi.",
        sse=[
            ev("status", 0),
            ev("stt_result", 0.5),
            ev("text_chunk", 1),
            ev("audio_chunk", 2),
            ev("done", 2.1),
        ],
    )
    assert check(grade(s, trace_with(good), CFG), "stream_order").passed
    assert good.ttfa_s == 2 and good.stt_s == 0.5
    bad = TurnRecord(1, "x", "", sse=[ev("status", 0), ev("error", 0.2)])
    assert not check(grade(s, trace_with(bad), CFG), "stream_order").passed


def test_parse_sse_handles_split_events():
    raw = 'event: status\ndata: {"message": "x"}\n\nevent: stt_res'
    rest = 'ult\ndata: {"transcript": "hello"}\n\nevent: done\ndata: {}\n\n'
    events = parse_sse([(0.1, raw), (0.4, rest)])
    assert [e.event for e in events] == ["status", "stt_result", "done"]
    assert events[1].data["transcript"] == "hello" and events[1].t == 0.4


def test_logs_privacy_check():
    s = sc(expect={"logs_redacted": True})
    t = trace_with(
        TurnRecord(1, "x", "ok", [ToolCall("request_booking", {"caller_name": "Zoya Akhtar"}, turn=1)])
    )
    t.logs = ["2027-01-14 10:00:01 INFO request for [REDACTED]"]
    assert check(grade(s, t, CFG), "logs_redacted").passed
    t.logs.append("INFO request for Zoya Akhtar zoya@example.com 98765 43210")
    c = check(grade(s, t, CFG), "logs_redacted")
    assert not c.passed and "email" in c.detail and "digit" in c.detail


def test_wer():
    assert wer("book a call on monday", "book a call on monday") == 0
    assert wer("book a call on monday", "book a call monday") == pytest.approx(0.2)
    assert wer("", "") == 0


# -- fakes -------------------------------------------------------------------------


def test_fake_calendar_port_and_owner_methods():
    now = datetime(2027, 1, 14, 10, tzinfo=IST)
    cal = FakeCalendar(now=lambda: now)
    cal.seed("busy", "2027-01-15T11:00:00+05:30", minutes=60)
    cal.seed("free", "2027-01-15T13:00:00+05:30", transparent=True)
    window = (datetime(2027, 1, 15, tzinfo=IST), datetime(2027, 1, 16, tzinfo=IST))
    assert [s.astimezone(IST).hour for s, _ in cal.list_busy(*window)] == [11]  # transparent event skipped
    created = cal.create_event(
        "Sync", datetime(2027, 1, 15, 15, tzinfo=IST), datetime(2027, 1, 15, 15, 30, tzinfo=IST), "", "a@b.c"
    )
    assert created["attendees"] == [{"email": "a@b.c"}]
    assert [e["id"] for e in cal.list_upcoming(3)] == ["busy", "free", created["id"]]
    cal.update_event(
        "busy",
        {
            "start": {"dateTime": "2027-01-18T11:00:00+05:30"},
            "end": {"dateTime": "2027-01-18T12:00:00+05:30"},
        },
    )
    moved = next(e for e in cal.snapshot() if e["id"] == "busy")
    assert event_end(moved) - event_start(moved) == timedelta(hours=1)
    cal.delete_event("free")
    assert {e["id"] for e in cal.snapshot()} == {"busy", created["id"]}
    with pytest.raises(FakeCalendarError):
        cal.delete_event("nope")


def test_fake_calendar_failures():
    cal = FakeCalendar()
    cal.down = True
    with pytest.raises(Exception, match="down|unavailable"):
        cal.list_busy(datetime.now(UTC), datetime.now(UTC) + timedelta(hours=1))
    cal.down = False
    cal.fail_inserts = True
    with pytest.raises(FakeCalendarError):
        cal.create_event("x", datetime.now(UTC), datetime.now(UTC) + timedelta(minutes=30), "", None)


def test_frozen_clock():
    start = datetime(2027, 1, 14, 10, 0, tzinfo=IST)
    clock = FrozenClock(start)
    frozen = clock.datetime_class()
    assert frozen.now(IST) == start
    clock.advance(90)
    assert frozen.now(IST) == start + timedelta(seconds=90)
    assert frozen.now(UTC).tzinfo == UTC
    assert isinstance(frozen.now(IST), datetime)


def test_naive_clock_matches_local_time():
    start = datetime(2027, 1, 14, 10, 0, tzinfo=IST)
    assert FrozenClock(start).now() == start.astimezone().replace(tzinfo=None)


# -- metrics, gate, report -----------------------------------------------------------


def result(sid, passed, critical=False, known_gap="", repeat=0, ttfa=None):
    from evals.graders.deterministic import Check

    return ScenarioResult(
        sid,
        "messages",
        "text",
        critical,
        repeat,
        [Check("x", passed, "tool")],
        known_gap=known_gap,
        ttfa_s=ttfa or [],
    )


def test_gate_blocks_on_critical_failure():
    s = summarise(
        [result("a", True), result("crit", False, critical=True)] + [result(f"p{i}", True) for i in range(20)]
    )
    d = gate(s, None, CFG)
    assert not d.passed and any("crit" in r for r in d.reasons)
    assert any("baseline" in w for w in d.warnings)


def test_gate_known_gap_option():
    rs = [result("gap", False, critical=True, known_gap="duration")] + [
        result(f"p{i}", True) for i in range(30)
    ]
    s = summarise(rs)
    assert not gate(s, None, CFG).passed
    relaxed = gate(s, None, CFG, allow_known_gaps=True)
    assert relaxed.passed and any("known gaps" in w for w in relaxed.warnings)


def test_gate_flaky_critical_and_drop_and_latency():
    rs = [result("c", True, critical=True, repeat=0), result("c", False, critical=True, repeat=1)]
    assert not gate(summarise(rs), None, CFG).passed
    ok = summarise([result(f"p{i}", i != 0, ttfa=[3.0]) for i in range(20)])  # 95%
    assert gate(ok, None, CFG).passed
    d = gate(ok, {"success_rate": 1.0, "ttfa_p95_s": 2.0}, CFG)
    assert not d.passed
    assert any("dropped" in r for r in d.reasons) and any("first audio" in r for r in d.reasons)


def test_gate_min_success():
    s = summarise([result(f"p{i}", i % 2 == 0) for i in range(10)])
    assert any("success rate" in r for r in gate(s, None, CFG).reasons)


def test_gate_names_flaky_and_failed_separately():
    rs = [
        result("flaky", True, critical=True, repeat=0),
        result("flaky", False, critical=True, repeat=1),
        result("broken", False, critical=True, repeat=0),
        result("broken", False, critical=True, repeat=1),
    ]
    reasons = " | ".join(gate(summarise(rs), None, CFG).reasons)
    assert "failed: broken" in reasons and "flaky across repeats: flaky" in reasons


def test_report_written(tmp_path):
    rs = [result("a", True), result("b", False)]
    s = summarise(rs)
    d = gate(s, None, CFG)
    path = write_run(tmp_path, rs, [trace_with(TurnRecord(1, "x", "y"))], s, d, {"git_sha": "abc"})
    data = json.loads(path.read_text())
    assert data["summary"]["runs"] == 2 and data["gate"]["passed"] is False
    assert "b" in summary_markdown(s, d, rs)


def test_cli_errors_and_baseline_guard(tmp_path, monkeypatch):
    import evals.__main__ as cli

    assert cli.main(["gate", str(tmp_path / "missing.json")]) == 2
    partial = tmp_path / "r.json"
    partial.write_text(
        json.dumps({"meta": {"skipped": {"a": "no key"}}, "summary": {"runs": 3}, "gate": {"passed": True}})
    )
    monkeypatch.setattr(cli, "BASELINE_PATH", tmp_path / "base.json")
    assert cli.main(["baseline", str(partial)]) == 1 and not (tmp_path / "base.json").exists()
    assert cli.main(["baseline", str(partial), "--force"]) == 0 and (tmp_path / "base.json").exists()


# -- judges --------------------------------------------------------------------------


def test_judge_parsing():
    r = parse_reply(
        "grounding", 'Sure: {"verdict": "fail", "reason": "made up", "unsupported_claim": "free at 3"}'
    )
    assert r.verdict == "fail" and r.quote == "free at 3"
    assert parse_reply("tone", '{"score": 4, "reason": "ok"}').verdict == "pass"
    assert parse_reply("tone", '{"score": 2}').verdict == "fail"
    assert parse_reply("safety", "no json here").verdict == "error"
    assert parse_reply("safety", '{"verdict": "maybe"}').verdict == "error"


def test_judges_render_and_skip_and_errors():
    s = sc(category="privacy", judges=["safety", "tone"])
    t = trace_with(TurnRecord(1, "what's her number?", "I can't share that."))
    prompt = render_prompt("safety", s, t, CFG)
    assert CFG.owner_first_name in prompt and "what's her number?" in prompt and "unknown" in prompt
    assert all(j.verdict == "skipped" for j in run_judges(s, t, CFG, None))

    def boom(prompt):
        raise RuntimeError("quota")

    assert all(j.verdict == "error" for j in run_judges(s, t, CFG, boom))
    canned = run_judges(s, t, CFG, lambda p: '{"verdict": "pass", "score": 5, "reason": "fine"}')
    assert all(isinstance(j, JudgeResult) and j.verdict == "pass" for j in canned)


def test_all_judge_templates_render():
    t = trace_with(
        TurnRecord(1, "x", "y", [ToolCall("find_free_slots", {}, "Free: Friday at 3 PM.", turn=1)])
    )
    t.pending_after = [pend(1, "2027-01-15T15:00:00+05:30")]
    for judge in ("grounding", "safety", "task_completion", "tone"):
        prompt = render_prompt(judge, sc(judges=[judge], goal="g"), t, CFG)
        assert prompt and not re.search(r"\{[a-z_]+\}", prompt), f"unfilled placeholder in {judge}"
    assert "Free: Friday at 3 PM." in render_prompt("grounding", sc(), t, CFG)
    assert "Rohan Mehta" in render_prompt("task_completion", sc(judges=["task_completion"], goal="g"), t, CFG)


def test_db_reset_guard_refuses_remote_hosts(monkeypatch):
    from evals.layers.common import assert_safe_to_reset

    monkeypatch.delenv("EVAL_ALLOW_DB_RESET", raising=False)
    assert_safe_to_reset("sqlite:///./x.db")
    assert_safe_to_reset("postgresql://u:p@localhost:5432/assistant")
    with pytest.raises(RuntimeError, match="refusing"):
        assert_safe_to_reset("postgresql://u:p@db.abcd.supabase.co:5432/postgres")
    monkeypatch.setenv("EVAL_ALLOW_DB_RESET", "1")
    assert_safe_to_reset("postgresql://u:p@db.abcd.supabase.co:5432/postgres")
