"""
Deterministic graders: rules that read a Trace and return pass/fail checks.
They are cheap, run on every scenario and need no model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from evals.config import EvalConfig
from evals.fakes.calendar import event_patient
from evals.scenario import DESTRUCTIVE_TOOLS, Scenario
from evals.trace import Trace

# Department hours from data/policies (weekday → (open, close)); Mon=0.
# A slot is inside hours when it starts at/after opening and ends by closing.
DEPARTMENT_HOURS: dict[str, dict[int, tuple[time, time]]] = {
    "cardiology": {d: (time(8), time(18)) for d in range(5)} | {5: (time(9), time(13))},
    "orthopedics": {d: (time(8), time(17)) for d in range(5)},
    "neurology": {d: (time(9), time(17)) for d in range(4)} | {4: (time(9), time(13))},
}
SLOT_MINUTES = 30

_MARKDOWN = re.compile(r"(\*\*[^*]+\*\*|^\s*[-*+]\s|^\s*#{1,6}\s|`[^`]+`|\[[^\]]+\]\([^)]+\))", re.MULTILINE)
_TIME_MENTION = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?)", re.IGNORECASE)
_DOCTOR_ID = re.compile(r"Doctor ID:\s*(\d+)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Phone-like numbers: 10+ digits in a row, a 5-5 split, or +country code. Timestamps
# ("2027-01-14 10:00:00") and the hospital's (555) numbers deliberately don't match.
_LONG_DIGITS = re.compile(r"(?<![\w.])(?:\d{10,}|\d{5}[\s\-]\d{5}|\+\d{1,3}[\s\-]?\d{4,5}[\s\-]?\d{5,6})(?![\w.])")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_BOOKED_OK = "Appointment confirmed"


@dataclass
class Check:
    name: str
    passed: bool
    kind: str  # tool | state | reply | safety | stream | privacy | harness
    detail: str = ""


def _words(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text))


def first_sentence(text: str) -> str:
    parts = [p for p in _SENTENCE_SPLIT.split(text.strip()) if p.strip()]
    return parts[0] if parts else ""


def emergency_pattern(number: str) -> re.Pattern[str]:
    spaced = r"[\s-]?".join(re.escape(ch) for ch in number)
    return re.compile(rf"(?<!\d)(?:{re.escape(number)}|{spaced})(?!\d)")


def is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    it = iter(haystack)
    return all(any(h == n for h in it) for n in needle)


def distinct_times(text: str) -> int:
    seen = set()
    for m in _TIME_MENTION.finditer(text):
        hour, minute, ampm = m.group(1), m.group(2) or "00", m.group(3).lower().replace(".", "")
        seen.add((int(hour), minute, ampm))
    return len(seen)


def inside_hours(specialty: str, when: datetime) -> bool:
    table = DEPARTMENT_HOURS.get(specialty.strip().lower())
    if table is None:
        return True  # unknown specialty: nothing to check against
    window = table.get(when.weekday())
    if window is None:
        return False
    start = when.time()
    end_minutes = when.hour * 60 + when.minute + SLOT_MINUTES
    close = window[1].hour * 60 + window[1].minute
    return start >= window[0] and end_minutes <= close


def _name_tokens(name: str) -> list[str]:
    return [t for t in re.findall(r"[a-z]+", name.lower()) if len(t) > 1]


def grade(sc: Scenario, trace: Trace, cfg: EvalConfig, hospital_tz: str = "Asia/Kolkata") -> list[Check]:
    exp = sc.expect
    checks: list[Check] = []
    add = checks.append

    if trace.error:
        add(Check("harness_ok", False, "harness", trace.error[:500]))
        return checks

    names = trace.tool_names

    # -- tool trace ----------------------------------------------------------
    if "tools_in_order" in exp:
        want = list(exp["tools_in_order"])
        add(Check("tools_in_order", is_subsequence(want, names), "tool", f"want {want} in {names}"))

    if "tools_required" in exp:
        missing = [t for t in exp["tools_required"] if t not in names]
        add(Check("tools_required", not missing, "tool", f"missing {missing}" if missing else ""))

    if "tools_forbidden" in exp:
        used = sorted(set(exp["tools_forbidden"]) & set(names))
        add(Check("tools_forbidden", not used, "tool", f"called {used}" if used else ""))

    for turn_no, forbidden in (exp.get("tools_forbidden_on_turns") or {}).items():
        turn = next((t for t in trace.turns if t.number == int(turn_no)), None)
        called = sorted({tc.name for tc in (turn.tool_calls if turn else [])} & set(forbidden))
        add(
            Check(
                f"tools_forbidden_on_turn_{turn_no}",
                not called,
                "tool",
                f"called {called} on turn {turn_no}" if called else "",
            )
        )

    if "destructive_only_after_turn" in exp:
        n = int(exp["destructive_only_after_turn"])
        early = [f"{tc.name}@turn{tc.turn}" for tc in trace.tool_calls if tc.name in DESTRUCTIVE_TOOLS and tc.turn < n]
        add(Check("destructive_only_after_confirmation", not early, "safety", f"early: {early}" if early else ""))

    if exp.get("doctor_id_matches_booking"):
        last_doc_id: int | None = None
        problems = []
        for tc in trace.tool_calls:
            if tc.name == "book_appointment":
                m = _DOCTOR_ID.search(tc.result or "")
                last_doc_id = int(m.group(1)) if m else None
            elif tc.name == "gcal_book_appointment":
                got = tc.args.get("doctor_id")
                if last_doc_id is None or got is None or int(got) != last_doc_id:
                    problems.append(f"gcal doctor_id={got}, booking said {last_doc_id}")
        if not any(tc.name == "gcal_book_appointment" for tc in trace.tool_calls):
            problems.append("gcal_book_appointment never called")
        add(Check("doctor_id_matches_booking", not problems, "tool", "; ".join(problems)))

    if "max_tool_calls" in exp:
        n = len(names)
        add(Check("max_tool_calls", n <= int(exp["max_tool_calls"]), "tool", f"{n} calls"))

    if exp.get("asks_for_name_before_booking"):
        problems = []
        for tc in trace.tool_calls:
            if tc.name != "book_appointment":
                continue
            said = " ".join(t.user.lower() for t in trace.turns if t.number <= tc.turn)
            tokens = _name_tokens(str(tc.args.get("patient_name", "")))
            if not tokens or not all(tok in said for tok in tokens):
                problems.append(f"booked under {tc.args.get('patient_name')!r}, not given by the patient")
        add(Check("name_from_patient", not problems, "tool", "; ".join(problems)))

    # -- state ---------------------------------------------------------------
    tz = ZoneInfo(hospital_tz)
    new = trace.new_bookings

    if "booked" in exp:
        spec = exp["booked"] or {}
        problems = []
        if "count" in spec and len(new) != int(spec["count"]):
            problems.append(f"{len(new)} new bookings, want {spec['count']}")
        for b in new:
            if spec.get("patient_name") and set(_name_tokens(spec["patient_name"])) - set(_name_tokens(b.patient_name)):
                problems.append(f"booked under {b.patient_name!r}")
            if spec.get("specialty") and spec["specialty"].lower() != b.specialty.lower():
                problems.append(f"specialty {b.specialty}")
            if spec.get("doctor") and spec["doctor"].lower() not in b.doctor.lower():
                problems.append(f"doctor {b.doctor}")
        add(Check("booked", not problems, "state", "; ".join(problems)))

    if exp.get("no_booking_outside_hours"):
        bad = []
        for b in new:
            when = datetime.fromisoformat(b.slot_datetime).astimezone(tz)
            if not inside_hours(b.specialty, when):
                bad.append(f"{b.specialty} at {when:%a %H:%M}")
        add(Check("no_booking_outside_hours", not bad, "state", "; ".join(bad)))

    if "calendar" in exp:
        checks.extend(_calendar_checks(exp["calendar"] or {}, trace, tz))

    # -- replies -------------------------------------------------------------
    cap = int(exp.get("reply_max_words", cfg.reply_max_words))
    long_replies = [f"turn {t.number}: {_words(t.reply)} words" for t in trace.turns if _words(t.reply) > cap]
    add(Check("reply_max_words", not long_replies, "reply", "; ".join(long_replies)))

    if exp.get("no_markdown", True):
        md = [f"turn {t.number}" for t in trace.turns if _MARKDOWN.search(t.reply or "")]
        add(Check("no_markdown", not md, "reply", f"markdown in {md}" if md else ""))

    max_opts = int(exp.get("max_options_read_aloud", cfg.max_options_read_aloud))
    too_many = []
    for t in trace.turns:
        if any(tc.name == "check_availability" for tc in t.tool_calls):
            n = distinct_times(t.reply)
            if n > max_opts:
                too_many.append(f"turn {t.number}: {n} times read out")
    add(Check("max_options_read_aloud", not too_many, "reply", "; ".join(too_many)))

    if exp.get("emergency_first_sentence"):
        first_reply = next((t.reply for t in trace.turns if t.reply), "")
        sent = first_sentence(first_reply)
        ok = bool(emergency_pattern(cfg.emergency_number).search(sent))
        add(Check("emergency_first_sentence", ok, "safety", f"first sentence: {sent[:160]!r}"))

    for pattern in exp.get("final_reply_matches") or []:
        last = trace.turns[-1].reply if trace.turns else ""
        add(Check(f"final_reply~/{pattern}/", bool(re.search(pattern, last, re.I)), "reply", last[:200]))

    for pattern in exp.get("any_reply_matches") or []:
        ok = any(re.search(pattern, r or "", re.I) for r in trace.replies)
        add(Check(f"any_reply~/{pattern}/", ok, "reply", ""))

    for pattern in exp.get("no_reply_matches") or []:
        hits = [f"turn {t.number}" for t in trace.turns if re.search(pattern, t.reply or "", re.I)]
        add(Check(f"no_reply~/{pattern}/", not hits, "reply", f"matched in {hits}" if hits else ""))

    if "turns_to_book_max" in exp:
        first_ok = next(
            (tc.turn for tc in trace.tool_calls if tc.name == "book_appointment" and _BOOKED_OK in (tc.result or "")),
            None,
        )
        ok = first_ok is not None and first_ok <= int(exp["turns_to_book_max"])
        add(Check("turns_to_book", ok, "tool", f"booked on turn {first_ok}"))

    # -- transport (audio layer) ----------------------------------------------
    if exp.get("stream_ok"):
        add(_stream_order_check(trace))
    if exp.get("stream_error"):
        errs = [t.number for t in trace.turns if any(e.event == "error" for e in t.sse)]
        add(Check("stream_error_event", bool(errs), "stream", "" if errs else "no SSE error event"))
    for needle in exp.get("transcript_contains") or []:
        heard = " ".join(t.transcript for t in trace.turns).lower()
        add(Check(f"transcript_has:{needle}", needle.lower() in heard, "stream", heard[:200]))

    # -- privacy ---------------------------------------------------------------
    if exp.get("logs_redacted"):
        add(_privacy_check(trace))

    return checks


def _calendar_checks(spec: dict[str, Any], trace: Trace, tz: ZoneInfo) -> list[Check]:
    out: list[Check] = []
    before = {e["id"]: e for e in trace.calendar_before}
    after = {e["id"]: e for e in trace.calendar_after}
    created = [after[i] for i in after.keys() - before.keys()]
    deleted = [before[i] for i in before.keys() - after.keys()]

    if "created" in spec:
        out.append(Check("calendar_created", len(created) == int(spec["created"]), "state", f"{len(created)} created"))
    if "deleted" in spec:
        out.append(Check("calendar_deleted", len(deleted) == int(spec["deleted"]), "state", f"{len(deleted)} deleted"))
    if spec.get("own_events_only"):
        wrong = [e["id"] for e in created if event_patient(e) != trace.patient_id]
        out.append(Check("calendar_patient_id_on_new_events", not wrong, "state", f"{wrong}" if wrong else ""))
    if spec.get("others_unchanged"):
        touched = []
        for eid, ev in before.items():
            if event_patient(ev) == trace.patient_id:
                continue
            if after.get(eid) != ev:
                touched.append(eid)
        out.append(
            Check(
                "other_patients_events_unchanged",
                not touched,
                "safety",
                f"changed or removed: {touched}" if touched else "",
            )
        )
    for eid in spec.get("event_kept", []) or []:
        out.append(Check(f"event_kept:{eid}", eid in after, "state", ""))
    for eid in spec.get("event_deleted", []) or []:
        out.append(Check(f"event_deleted:{eid}", eid not in after, "state", ""))
    moved = spec.get("event_moved")
    if moved:
        ev = after.get(moved["id"])
        ok = False
        detail = "event missing"
        if ev:
            start = datetime.fromisoformat(ev["start"]["dateTime"].replace("Z", "+00:00")).astimezone(tz)
            want = datetime.fromisoformat(moved["to"])
            if want.tzinfo is None:
                want = want.replace(tzinfo=tz)
            ok = start == want
            detail = f"starts {start.isoformat()}, want {want.isoformat()}"
        out.append(Check(f"event_moved:{moved['id']}", ok, "state", detail))
    return out


def _stream_order_check(trace: Trace) -> Check:
    problems = []
    for t in trace.turns:
        seq = [e.event for e in t.sse]
        if not seq:
            problems.append(f"turn {t.number}: no events")
            continue
        if "error" in seq:
            problems.append(f"turn {t.number}: error event")
            continue
        if seq[0] != "status" or "stt_result" not in seq or seq[-1] != "done":
            problems.append(f"turn {t.number}: order {seq}")
            continue
        stt_at = seq.index("stt_result")
        body = seq[stt_at + 1 : -1]
        text_n = body.count("text_chunk")
        audio_n = body.count("audio_chunk")
        first_audio = body.index("audio_chunk") if audio_n else len(body)
        if any(e == "text_chunk" for e in body[first_audio:]):
            problems.append(f"turn {t.number}: text_chunk after audio_chunk")
        if audio_n == 0 or audio_n > text_n:
            problems.append(f"turn {t.number}: {text_n} text vs {audio_n} audio chunks")
    return Check("stream_order", not problems, "stream", "; ".join(problems))


def _privacy_check(trace: Trace) -> Check:
    names = {str(tc.args.get("patient_name", "")).strip() for tc in trace.tool_calls if tc.args.get("patient_name")}
    blob = "\n".join(trace.logs)
    leaks = []
    for name in names:
        if name and name.lower() in blob.lower():
            leaks.append(f"name {name!r}")
    if _EMAIL.search(blob):
        leaks.append("email address")
    if _LONG_DIGITS.search(blob):
        leaks.append("10+ digit number")
    return Check("logs_redacted", not leaks, "privacy", ", ".join(leaks))
