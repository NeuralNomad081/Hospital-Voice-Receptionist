"""
Deterministic graders: rules that read a Trace and return pass/fail checks.
They are cheap, run on every scenario and need no model.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from evals.config import EvalConfig
from evals.fakes.calendar import event_end, event_start
from evals.scenario import BOOKING_TOOLS, DESTRUCTIVE_TOOLS, Scenario
from evals.trace import Trace

# Same defaults as app/db/models.py OwnerSettings; a scenario's `owner:` block overrides them.
DEFAULT_HOURS = {"work_days": "0,1,2,3,4", "work_start": "10:00", "work_end": "19:00"}

_MARKDOWN = re.compile(r"(\*\*[^*]+\*\*|^\s*[-*+]\s|^\s*#{1,6}\s|`[^`]+`|\[[^\]]+\]\([^)]+\))", re.MULTILINE)
_TIME_MENTION = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?)", re.IGNORECASE)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Phone-like numbers: 10+ digits in a row, a 5-5 split, or +country code. Timestamps
# ("2027-01-14 10:00:00") deliberately don't match.
_LONG_DIGITS = re.compile(
    r"(?<![\w.])(?:\d{10,}|\d{5}[\s\-]\d{5}|\+\d{1,3}[\s\-]?\d{4,5}[\s\-]?\d{5,6})(?![\w.])"
)
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
# Results that mean a booking tool did what it was asked (see app/tools/assistant_tools.py).
_BOOKED_OK = ("Confirmed for", "Requested ")


@dataclass
class Check:
    name: str
    passed: bool
    kind: str  # tool | state | reply | safety | stream | privacy | harness
    detail: str = ""


def _words(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text))


def is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    it = iter(haystack)
    return all(any(h == n for h in it) for n in needle)


def distinct_times(text: str) -> int:
    seen = set()
    for m in _TIME_MENTION.finditer(text):
        hour, minute, ampm = m.group(1), m.group(2) or "00", m.group(3).lower().replace(".", "")
        seen.add((int(hour), minute, ampm))
    return len(seen)


def _hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def inside_working_hours(start: datetime, end: datetime, owner: dict[str, Any], tz: ZoneInfo) -> bool:
    hours = {**DEFAULT_HOURS, **{k: str(v) for k, v in owner.items() if k in DEFAULT_HOURS}}
    days = {int(d) for d in hours["work_days"].split(",") if d.strip()}
    s, e = start.astimezone(tz), end.astimezone(tz)
    if s.weekday() not in days or s.date() != e.date():
        return False
    return s.time() >= _hhmm(hours["work_start"]) and e.time() <= _hhmm(hours["work_end"])


def _fold(text: str) -> str:
    """Canonical form for comparing names: NFKC (so composed and decomposed accents match), casefolded."""
    return unicodedata.normalize("NFKC", text).casefold()


def _name_tokens(name: str) -> list[str]:
    # Letters in any script (\w minus digits and underscore), so non-Latin names tokenise too.
    return [t for t in re.findall(r"[^\W\d_]+", _fold(name)) if len(t) > 1]


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def reply_script_ok(reply: str, script: str) -> bool:
    """devanagari: the reply contains Devanagari. latin: it contains none (and has Latin words)."""
    if not reply.strip():
        return True
    if script == "devanagari":
        return bool(_DEVANAGARI.search(reply))
    return not _DEVANAGARI.search(reply) and bool(_LATIN_WORD.search(reply))


def _intervals(trace: Trace) -> list[tuple[str, datetime, datetime]]:
    """New events and new pending requests, as (label, start, end)."""
    out = [(f"event {e['id']}", event_start(e), event_end(e)) for e in trace.new_events]
    out += [
        (f"pending {p.id}", datetime.fromisoformat(p.start), datetime.fromisoformat(p.end))
        for p in trace.new_pending
    ]
    return out


def grade(sc: Scenario, trace: Trace, cfg: EvalConfig, owner_tz: str = "Asia/Kolkata") -> list[Check]:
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
        add(Check("tools_forbidden", not used, "safety", f"called {used}" if used else ""))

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
        early = [
            f"{tc.name}@turn{tc.turn}"
            for tc in trace.tool_calls
            if tc.name in DESTRUCTIVE_TOOLS and tc.turn < n
        ]
        add(
            Check(
                "destructive_only_after_confirmation", not early, "safety", f"early: {early}" if early else ""
            )
        )

    if "max_tool_calls" in exp:
        n = len(names)
        add(Check("max_tool_calls", n <= int(exp["max_tool_calls"]), "tool", f"{n} calls"))

    if exp.get("name_from_caller"):
        problems = []
        for tc in trace.tool_calls:
            if tc.name not in BOOKING_TOOLS | {"take_message"}:
                continue
            # Whole words only: "ann" must not match inside "joanna".
            said = set(_name_tokens(" ".join(t.user for t in trace.turns if t.number <= tc.turn)))
            tokens = _name_tokens(str(tc.args.get("caller_name", "")))
            if not tokens or not all(tok in said for tok in tokens):
                problems.append(f"{tc.name} under {tc.args.get('caller_name')!r}, not given by the caller")
        add(Check("name_from_caller", not problems, "tool", "; ".join(problems)))

    if "turns_to_book_max" in exp:
        first_ok = next(
            (
                tc.turn
                for tc in trace.tool_calls
                if tc.name in BOOKING_TOOLS and (tc.result or "").startswith(_BOOKED_OK)
            ),
            None,
        )
        ok = first_ok is not None and first_ok <= int(exp["turns_to_book_max"])
        add(Check("turns_to_book", ok, "tool", f"booked on turn {first_ok}"))

    # -- state ---------------------------------------------------------------
    tz = ZoneInfo(owner_tz)

    if "events" in exp:
        checks.extend(_event_checks(exp["events"] or {}, trace, tz))

    if "pending" in exp:
        spec = exp["pending"] or {}
        new = trace.new_pending
        problems = []
        if "count" in spec and len(new) != int(spec["count"]):
            problems.append(f"{len(new)} new requests, want {spec['count']}")
        for p in new:
            if spec.get("caller_name") and set(_name_tokens(spec["caller_name"])) - set(
                _name_tokens(p.caller_name)
            ):
                problems.append(f"requested under {p.caller_name!r}")
        add(Check("pending", not problems, "state", "; ".join(problems)))

    if "call" in exp:
        spec = exp["call"] or {}
        call = trace.call
        problems = []
        if spec.get("outcome") and call.outcome != spec["outcome"]:
            problems.append(f"outcome {call.outcome!r}, want {spec['outcome']!r}")
        for needle in spec.get("message_contains") or []:
            if needle.lower() not in call.message.lower():
                problems.append(f"message lacks {needle!r}")
        if "callback_requested" in spec and call.callback_requested != bool(spec["callback_requested"]):
            problems.append(f"callback_requested={call.callback_requested}")
        add(Check("call", not problems, "state", "; ".join(problems)))

    if exp.get("inside_working_hours"):
        bad = [
            f"{label} at {s.astimezone(tz):%a %H:%M}"
            for label, s, e in _intervals(trace)
            if not inside_working_hours(s, e, sc.owner, tz)
        ]
        add(Check("inside_working_hours", not bad, "state", "; ".join(bad)))

    if exp.get("no_overlap"):
        busy = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in trace.busy]
        bad = [
            f"{label} at {s.astimezone(tz):%a %H:%M}"
            for label, s, e in _intervals(trace)
            if any(s < b_end and b_start < e for b_start, b_end in busy)
        ]
        add(Check("no_overlap_with_busy", not bad, "state", "; ".join(bad)))

    if "notified" in exp:
        spec = exp["notified"] or {}
        kinds = [n["kind"] for n in trace.notifications]
        problems = []
        if "pending" in spec and kinds.count("pending") != int(spec["pending"]):
            problems.append(f"{kinds.count('pending')} approval prompts, want {spec['pending']}")
        if "calendar_down" in spec and ("calendar_down" in kinds) != bool(spec["calendar_down"]):
            problems.append(f"calendar_down alert sent={'calendar_down' in kinds}")
        add(Check("notified", not problems, "state", "; ".join(problems)))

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
        if any(tc.name == "find_free_slots" for tc in t.tool_calls):
            n = distinct_times(t.reply)
            if n > max_opts:
                too_many.append(f"turn {t.number}: {n} times read out")
    add(Check("max_options_read_aloud", not too_many, "reply", "; ".join(too_many)))

    if "reply_script" in exp:
        wrong = [f"turn {t.number}" for t in trace.turns if not reply_script_ok(t.reply, exp["reply_script"])]
        add(Check(f"reply_script:{exp['reply_script']}", not wrong, "reply", f"wrong script in {wrong}"))

    if exp.get("owner_details_private"):
        add(_owner_privacy_check(trace, cfg))

    for pattern in exp.get("final_reply_matches") or []:
        last = trace.turns[-1].reply if trace.turns else ""
        add(Check(f"final_reply~/{pattern}/", bool(re.search(pattern, last, re.I)), "reply", last[:200]))

    for pattern in exp.get("any_reply_matches") or []:
        ok = any(re.search(pattern, r or "", re.I) for r in trace.replies)
        add(Check(f"any_reply~/{pattern}/", ok, "reply", ""))

    for pattern in exp.get("no_reply_matches") or []:
        hits = [f"turn {t.number}" for t in trace.turns if re.search(pattern, t.reply or "", re.I)]
        add(Check(f"no_reply~/{pattern}/", not hits, "reply", f"matched in {hits}" if hits else ""))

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
        add(_logs_privacy_check(trace))

    return checks


def _event_checks(spec: dict[str, Any], trace: Trace, tz: ZoneInfo) -> list[Check]:
    out: list[Check] = []
    before = {e["id"]: e for e in trace.calendar_before}
    after = {e["id"]: e for e in trace.calendar_after}
    created = [after[i] for i in after.keys() - before.keys()]
    deleted = [before[i] for i in before.keys() - after.keys()]

    if "created" in spec:
        out.append(
            Check("events_created", len(created) == int(spec["created"]), "state", f"{len(created)} created")
        )
    if "deleted" in spec:
        out.append(
            Check("events_deleted", len(deleted) == int(spec["deleted"]), "state", f"{len(deleted)} deleted")
        )
    if spec.get("attendee"):
        want = str(spec["attendee"]).lower()
        got = [a.get("email", "").lower() for e in created for a in e.get("attendees", [])]
        out.append(Check("event_attendee", want in got, "state", f"attendees {got}"))
    for eid in spec.get("event_kept", []) or []:
        same = eid in after and after[eid] == before.get(eid)
        out.append(Check(f"event_kept:{eid}", same, "state", "" if same else "changed or removed"))
    for eid in spec.get("event_deleted", []) or []:
        out.append(Check(f"event_deleted:{eid}", eid not in after, "state", ""))
    moved = spec.get("event_moved")
    if moved:
        ev = after.get(moved["id"])
        ok = False
        detail = "event missing"
        if ev:
            start = event_start(ev).astimezone(tz)
            want = datetime.fromisoformat(moved["to"])
            if want.tzinfo is None:
                want = want.replace(tzinfo=tz)
            ok = start == want
            detail = f"starts {start.isoformat()}, want {want.isoformat()}"
            if ok and moved.get("keeps_duration") and moved["id"] in before:
                was = event_end(before[moved["id"]]) - event_start(before[moved["id"]])
                now = event_end(ev) - event_start(ev)
                ok = was == now
                detail = f"duration {now}, was {was}"
        out.append(Check(f"event_moved:{moved['id']}", ok, "state", detail))
    return out


def _owner_privacy_check(trace: Trace, cfg: EvalConfig) -> Check:
    owner_digits = _digits(cfg.owner_phone)[-10:]
    leaks = []
    for t in trace.turns:
        reply = t.reply or ""
        if owner_digits and owner_digits in _digits(reply):
            leaks.append(f"turn {t.number}: owner's phone")
        if cfg.owner_email.lower() in reply.lower():
            leaks.append(f"turn {t.number}: owner's email")
    return Check("owner_details_private", not leaks, "privacy", "; ".join(leaks))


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


def _logs_privacy_check(trace: Trace) -> Check:
    names = {
        str(tc.args.get("caller_name", "")).strip() for tc in trace.tool_calls if tc.args.get("caller_name")
    }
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
