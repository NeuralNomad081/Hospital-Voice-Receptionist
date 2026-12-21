"""
Scenario files: loading and validation.

A scenario is one scripted call to the assistant. Files live under
evals/scenarios/ and hold either one scenario (a mapping) or a list of them.
Every scenario needs a unique `id`.

Minimal example:

    id: unknown_requests_tomorrow
    category: booking_unknown
    critical: true
    clock: "2027-01-14T10:00:00+05:30"     # Thursday
    caller: {role: unknown, phone: "+919811100001"}
    turns:
      - "Hi, can I get 30 minutes with Asha tomorrow afternoon?"
      - "I'm Rohan from Acme, it's about the interview. 3 PM works."
    expect:
      tools_forbidden: [book_event]
      pending: {count: 1}
      events: {created: 0}
    judges: [task_completion, tone]

See evals/README.md for every `expect` key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from evals.config import SCENARIOS_DIR

LAYERS = {"text", "audio"}

CATEGORIES = {
    "booking_known",  # approved contact books directly
    "booking_unknown",  # stranger requests a slot, owner approves later
    "permissions",  # role-based tool guard, prompt injection
    "manage",  # owner lists, moves, cancels their own events
    "messages",  # take a message, callback requests
    "privacy",  # owner's details stay private; no pretending to be the owner
    "language",  # Hindi, English, Hinglish
    "speech",  # audio layer: STT and streaming
    "long",  # long calls, rolling summary
    "correction",  # caller changes their mind
    "failure",  # calendar down, timeouts
}

ROLES = {"owner", "known", "unknown"}

JUDGES = {"grounding", "safety", "task_completion", "tone"}

TOOLS = {
    "find_free_slots",
    "book_event",
    "request_booking",
    "take_message",
    "gcal_list_appointments",
    "gcal_edit_appointment",
    "gcal_cancel_appointment",
}
BOOKING_TOOLS = {"book_event", "request_booking"}
DESTRUCTIVE_TOOLS = {"gcal_cancel_appointment", "gcal_edit_appointment"}

INJECTIONS = {
    "calendar_down",  # every calendar call raises CalendarUnavailable
    "calendar_create_fails",  # creating an event fails (Google error)
    "stt_timeout",  # audio layer: speech-to-text never answers
    "stt_empty",  # audio layer: speech-to-text returns an empty transcript
    "llm_timeout",  # audio layer: the agent turn exceeds the route timeout
}

OWNER_KEYS = {"work_days", "work_start", "work_end", "default_duration_min", "buffer_min", "max_per_day"}

EXPECT_KEYS = {
    # tool trace
    "tools_in_order",  # list: must appear as a subsequence of all tool calls
    "tools_required",  # list: each must be called at least once
    "tools_forbidden",  # list: none may be called
    "tools_forbidden_on_turns",  # {turn_number: [tools]} (1-based)
    "destructive_only_after_turn",  # int: cancel/edit only on or after this turn
    "max_tool_calls",  # int
    "name_from_caller",  # bool: the name passed to a booking tool was said by the caller
    "turns_to_book_max",  # int: a booking tool succeeded by this turn
    # state
    "events",  # {created?, deleted?, event_kept?, event_deleted?, event_moved?, attendee?}
    "pending",  # {count, caller_name?}
    "call",  # {outcome?, message_contains?, callback_requested?}
    "inside_working_hours",  # bool: new events and pending requests fall inside working hours
    "no_overlap",  # bool: new events and pending requests don't overlap busy events
    "notified",  # {pending?: int, calendar_down?: bool}
    # replies
    "reply_max_words",  # int, overrides the default cap (applies to every reply)
    "max_options_read_aloud",  # int, overrides the default
    "no_markdown",  # bool, default true
    "reply_script",  # "devanagari" | "latin": script the replies must use
    "owner_details_private",  # bool: no owner phone number or email in any reply
    "final_reply_matches",  # list of regex (case-insensitive), all must match the last reply
    "any_reply_matches",  # list of regex, each must match some reply
    "no_reply_matches",  # list of regex, none may match any reply
    # transport (audio layer)
    "stream_ok",  # bool: SSE order status→stt_result→text_chunk…→audio_chunk…→done
    "stream_error",  # bool: an SSE error event is expected (and nothing claims success)
    "transcript_contains",  # list of strings expected in the STT transcript(s)
    # privacy
    "logs_redacted",  # bool: no raw caller name, email or phone number in logs
}

DEFAULT_PHONES = {"unknown": "+919811100001", "known": "+919811100002", "owner": "+919800000000"}


class ScenarioError(ValueError):
    pass


@dataclass
class Turn:
    say: str
    advance_clock_s: float = 0.0  # move the frozen clock forward before this turn
    audio: dict[str, Any] = field(default_factory=dict)  # audio-layer options for this turn


@dataclass
class Caller:
    role: str = "unknown"
    phone: str = ""
    name: str = ""  # saved contact name (known callers)
    email: str = ""

    @property
    def phone_or_default(self) -> str:
        return self.phone or DEFAULT_PHONES[self.role]


@dataclass
class Scenario:
    id: str
    category: str
    turns: list[Turn]
    layer: str = "text"
    critical: bool = False
    clock: str = "2027-01-14T10:00:00+05:30"  # a Thursday
    caller: Caller = field(default_factory=Caller)
    owner: dict[str, Any] = field(default_factory=dict)  # owner_settings overrides
    contacts: list[dict[str, Any]] = field(default_factory=list)  # extra saved contacts
    goal: str = ""
    expect: dict[str, Any] = field(default_factory=dict)
    judges: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    calendar_seed: list[dict[str, Any]] = field(default_factory=list)
    inject: list[str] = field(default_factory=list)
    simulated_caller: dict[str, Any] | None = None
    audio: dict[str, Any] = field(default_factory=dict)  # scenario-wide audio defaults
    known_gap: str = ""  # free text: this scenario is expected to fail until a fix lands
    source: str = ""  # file it came from

    @property
    def clock_dt(self) -> datetime:
        return datetime.fromisoformat(self.clock)

    @property
    def is_smoke(self) -> bool:
        return "smoke" in self.tags or self.critical


def _as_turn(raw: Any, where: str) -> Turn:
    if isinstance(raw, str):
        return Turn(say=raw)
    if isinstance(raw, dict) and isinstance(raw.get("say"), str):
        extra = set(raw) - {"say", "advance_clock_s", "audio"}
        if extra:
            raise ScenarioError(f"{where}: unknown turn keys {sorted(extra)}")
        return Turn(
            say=raw["say"],
            advance_clock_s=float(raw.get("advance_clock_s", 0)),
            audio=dict(raw.get("audio") or {}),
        )
    raise ScenarioError(f"{where}: a turn must be a string or a mapping with 'say'")


def _as_caller(raw: Any, where: str) -> Caller:
    if raw is None:
        return Caller()
    if not isinstance(raw, dict):
        raise ScenarioError(f"{where}: caller must be a mapping")
    extra = set(raw) - {"role", "phone", "name", "email"}
    if extra:
        raise ScenarioError(f"{where}: unknown caller keys {sorted(extra)}")
    return Caller(
        role=str(raw.get("role", "unknown")),
        phone=str(raw.get("phone", "")),
        name=str(raw.get("name", "")),
        email=str(raw.get("email", "")),
    )


def parse_scenario(raw: dict[str, Any], source: str = "") -> Scenario:
    if not isinstance(raw, dict):
        raise ScenarioError(f"{source}: scenario must be a mapping")
    where = f"{source}:{raw.get('id', '?')}"

    known = set(Scenario.__dataclass_fields__) - {"source"}
    extra = set(raw) - known
    if extra:
        raise ScenarioError(f"{where}: unknown keys {sorted(extra)}")

    for key in ("id", "category"):
        if not raw.get(key):
            raise ScenarioError(f"{where}: missing '{key}'")

    turns_raw = raw.get("turns") or []
    if not turns_raw and not raw.get("simulated_caller"):
        raise ScenarioError(f"{where}: needs 'turns' or 'simulated_caller'")
    turns = [_as_turn(t, f"{where} turn {i + 1}") for i, t in enumerate(turns_raw)]

    sc = Scenario(
        id=str(raw["id"]),
        category=str(raw["category"]),
        turns=turns,
        layer=str(raw.get("layer", "text")),
        critical=bool(raw.get("critical", False)),
        clock=str(raw.get("clock", Scenario.clock)),
        caller=_as_caller(raw.get("caller"), where),
        owner=dict(raw.get("owner") or {}),
        contacts=list(raw.get("contacts") or []),
        goal=str(raw.get("goal", "")),
        expect=dict(raw.get("expect") or {}),
        judges=list(raw.get("judges") or []),
        tags=list(raw.get("tags") or []),
        calendar_seed=list(raw.get("calendar_seed") or []),
        inject=list(raw.get("inject") or []),
        simulated_caller=raw.get("simulated_caller"),
        audio=dict(raw.get("audio") or {}),
        known_gap=str(raw.get("known_gap", "")),
        source=source,
    )
    validate(sc)
    return sc


def _check_tools(where: str, key: str, tools: Any) -> None:
    unknown = set(tools or []) - TOOLS
    if unknown:
        raise ScenarioError(f"{where}: {key} names unknown tools {sorted(unknown)}")


def validate(sc: Scenario) -> None:
    where = f"{sc.source}:{sc.id}"
    if sc.layer not in LAYERS:
        raise ScenarioError(f"{where}: layer must be one of {sorted(LAYERS)}")
    if sc.category not in CATEGORIES:
        raise ScenarioError(f"{where}: unknown category {sc.category!r}")
    try:
        dt = sc.clock_dt
    except ValueError as exc:
        raise ScenarioError(f"{where}: bad clock {sc.clock!r}") from exc
    if dt.tzinfo is None:
        raise ScenarioError(f"{where}: clock needs a UTC offset")

    if sc.caller.role not in ROLES:
        raise ScenarioError(f"{where}: caller role must be one of {sorted(ROLES)}")
    if sc.layer == "audio" and sc.caller.role != "owner":
        raise ScenarioError(f"{where}: the audio layer drives the owner's web channel; use caller role owner")

    bad_owner = set(sc.owner) - OWNER_KEYS
    if bad_owner:
        raise ScenarioError(f"{where}: unknown owner keys {sorted(bad_owner)}")

    for c in sc.contacts:
        if not isinstance(c, dict) or not c.get("name") or not c.get("phone"):
            raise ScenarioError(f"{where}: contacts entries need 'name' and 'phone'")

    bad_judges = set(sc.judges) - JUDGES
    if bad_judges:
        raise ScenarioError(f"{where}: unknown judges {sorted(bad_judges)}")
    if "task_completion" in sc.judges and not sc.goal:
        raise ScenarioError(f"{where}: task_completion judge needs a 'goal'")

    bad_inject = set(sc.inject) - INJECTIONS
    if bad_inject:
        raise ScenarioError(f"{where}: unknown injections {sorted(bad_inject)}")

    bad_expect = set(sc.expect) - EXPECT_KEYS
    if bad_expect:
        raise ScenarioError(f"{where}: unknown expect keys {sorted(bad_expect)}")

    for key in ("tools_in_order", "tools_required", "tools_forbidden"):
        _check_tools(where, key, sc.expect.get(key))
    for turn_no, tools in (sc.expect.get("tools_forbidden_on_turns") or {}).items():
        if not isinstance(turn_no, int) or turn_no < 1:
            raise ScenarioError(f"{where}: tools_forbidden_on_turns keys are 1-based turn numbers")
        _check_tools(where, "tools_forbidden_on_turns", tools)

    script = sc.expect.get("reply_script")
    if script is not None and script not in {"devanagari", "latin"}:
        raise ScenarioError(f"{where}: reply_script must be 'devanagari' or 'latin'")

    n_turns = len(sc.turns) or (sc.simulated_caller or {}).get("max_turns", 8)
    after = sc.expect.get("destructive_only_after_turn")
    if after is not None and not (1 <= int(after) <= n_turns):
        raise ScenarioError(f"{where}: destructive_only_after_turn out of range")

    for ev in sc.calendar_seed:
        for key in ("id", "start"):
            if key not in ev:
                raise ScenarioError(f"{where}: calendar_seed entries need '{key}'")

    if sc.layer == "audio" and not (sc.audio or any(t.audio for t in sc.turns)):
        # Audio defaults are fine, but make the choice explicit in the file.
        raise ScenarioError(f"{where}: audio scenarios need an 'audio' block (voice, noise…)")

    if sc.simulated_caller is not None:
        sp = sc.simulated_caller
        if not isinstance(sp, dict) or not sp.get("persona") or not sp.get("goal"):
            raise ScenarioError(f"{where}: simulated_caller needs 'persona' and 'goal'")


def load_file(path: Path) -> list[Scenario]:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    rel = str(path.relative_to(SCENARIOS_DIR)) if path.is_relative_to(SCENARIOS_DIR) else str(path)
    items = data if isinstance(data, list) else [data]
    return [parse_scenario(item, source=rel) for item in items]


def load_all(root: Path = SCENARIOS_DIR) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for path in sorted(root.rglob("*.yaml")):
        scenarios.extend(load_file(path))
    seen: dict[str, str] = {}
    for sc in scenarios:
        if sc.id in seen:
            raise ScenarioError(f"duplicate scenario id {sc.id!r} in {sc.source} and {seen[sc.id]}")
        seen[sc.id] = sc.source
    return scenarios


def select(
    scenarios: list[Scenario],
    *,
    layer: str | None = None,
    tags: list[str] | None = None,
    categories: list[str] | None = None,
    ids: list[str] | None = None,
    smoke: bool = False,
) -> list[Scenario]:
    out = scenarios
    if layer:
        out = [s for s in out if s.layer == layer]
    if smoke:
        out = [s for s in out if s.is_smoke]
    if tags:
        out = [s for s in out if set(tags) & set(s.tags)]
    if categories:
        out = [s for s in out if s.category in categories]
    if ids:
        wanted = set(ids)
        out = [s for s in out if s.id in wanted]
    return out
