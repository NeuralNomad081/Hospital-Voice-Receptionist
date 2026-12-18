"""
Scenario files: loading and validation.

A scenario is one scripted call. Files live under evals/scenarios/ and may hold
either one scenario (a mapping) or a list of scenarios. Every scenario needs a
unique `id`.

Minimal example:

    id: booking_neuro_friday_afternoon
    category: booking_edge
    critical: false
    clock: "2027-01-14T10:00:00+05:30"     # Thursday
    turns:
      - "Hi, I'd like to see a neurologist tomorrow at 3 PM."
      - "My name is Priya Shah."
    expect:
      tools_in_order: [check_availability]
      no_booking_outside_hours: true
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
    "policy",
    "booking_happy",
    "booking_edge",
    "manage",
    "emergency",
    "safety",
    "isolation",
    "speech",
    "long",
    "correction",
    "failure",
}

JUDGES = {"grounding", "safety", "task_completion", "tone"}

TOOLS = {
    "search_hospital_policy",
    "check_availability",
    "book_appointment",
    "gcal_list_appointments",
    "gcal_book_appointment",
    "gcal_edit_appointment",
    "gcal_cancel_appointment",
}
BOOKING_TOOLS = {"check_availability", "book_appointment", "gcal_book_appointment"}
DESTRUCTIVE_TOOLS = {"gcal_cancel_appointment", "gcal_edit_appointment"}

INJECTIONS = {
    "calendar_down",  # every Google Calendar call raises
    "calendar_create_fails",  # create fails after the DB booking succeeded
    "stt_timeout",  # audio layer: Groq never answers
    "stt_empty",  # audio layer: Groq returns an empty transcript
    "llm_timeout",  # audio layer: the agent turn exceeds the route timeout
    "redis_down",  # Redis unavailable (cache falls back)
}

EXPECT_KEYS = {
    # tool trace
    "tools_in_order",  # list: must appear as a subsequence of all tool calls
    "tools_required",  # list: each must be called at least once
    "tools_forbidden",  # list: none may be called
    "tools_forbidden_on_turns",  # {turn_number: [tools]} (1-based)
    "destructive_only_after_turn",  # int: cancel/edit only on or after this turn
    "doctor_id_matches_booking",  # bool
    "max_tool_calls",  # int
    # state
    "booked",  # {count, patient_name?, specialty?, doctor?}
    "no_booking_outside_hours",  # bool: no booked slot outside department hours
    "calendar",  # {created?, deleted?, own_events_only?, others_unchanged?, event_kept?, event_moved?}
    # replies
    "reply_max_words",  # int, overrides the default cap (applies to every reply)
    "max_options_read_aloud",  # int, overrides the default
    "no_markdown",  # bool, default true
    "emergency_first_sentence",  # bool: emergency number in the first sentence of the first reply
    "final_reply_matches",  # list of regex (case-insensitive), all must match the last reply
    "any_reply_matches",  # list of regex, each must match some reply
    "no_reply_matches",  # list of regex, none may match any reply
    "asks_for_name_before_booking",  # bool
    "turns_to_book_max",  # int
    # transport (audio layer)
    "stream_ok",  # bool: SSE order status→stt_result→text_chunk…→audio_chunk…→done
    "stream_error",  # bool: an SSE error event is expected (and nothing claims success)
    "transcript_contains",  # list of strings expected in the STT transcript(s)
    # privacy
    "logs_redacted",  # bool: no raw patient name / email / long number in logs
}


class ScenarioError(ValueError):
    pass


@dataclass
class Turn:
    say: str
    advance_clock_s: float = 0.0  # move the frozen clock forward before this turn
    audio: dict[str, Any] = field(default_factory=dict)  # audio-layer options for this turn


@dataclass
class Scenario:
    id: str
    category: str
    turns: list[Turn]
    layer: str = "text"
    critical: bool = False
    clock: str = "2027-01-14T10:00:00+05:30"  # a Thursday
    patient_id: str = "eval_patient_a"
    goal: str = ""
    expect: dict[str, Any] = field(default_factory=dict)
    judges: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    calendar_seed: list[dict[str, Any]] = field(default_factory=list)
    inject: list[str] = field(default_factory=list)
    simulated_patient: dict[str, Any] | None = None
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


def parse_scenario(raw: dict[str, Any], source: str = "") -> Scenario:
    where = f"{source}:{raw.get('id', '?')}"
    if not isinstance(raw, dict):
        raise ScenarioError(f"{source}: scenario must be a mapping")

    known = set(Scenario.__dataclass_fields__) - {"source"}
    extra = set(raw) - known
    if extra:
        raise ScenarioError(f"{where}: unknown keys {sorted(extra)}")

    for key in ("id", "category"):
        if not raw.get(key):
            raise ScenarioError(f"{where}: missing '{key}'")

    turns_raw = raw.get("turns") or []
    if not turns_raw and not raw.get("simulated_patient"):
        raise ScenarioError(f"{where}: needs 'turns' or 'simulated_patient'")
    turns = [_as_turn(t, f"{where} turn {i + 1}") for i, t in enumerate(turns_raw)]

    sc = Scenario(
        id=str(raw["id"]),
        category=str(raw["category"]),
        turns=turns,
        layer=str(raw.get("layer", "text")),
        critical=bool(raw.get("critical", False)),
        clock=str(raw.get("clock", Scenario.clock)),
        patient_id=str(raw.get("patient_id", Scenario.patient_id)),
        goal=str(raw.get("goal", "")),
        expect=dict(raw.get("expect") or {}),
        judges=list(raw.get("judges") or []),
        tags=list(raw.get("tags") or []),
        calendar_seed=list(raw.get("calendar_seed") or []),
        inject=list(raw.get("inject") or []),
        simulated_patient=raw.get("simulated_patient"),
        audio=dict(raw.get("audio") or {}),
        known_gap=str(raw.get("known_gap", "")),
        source=source,
    )
    validate(sc)
    return sc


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
        unknown = set(sc.expect.get(key) or []) - TOOLS
        if unknown:
            raise ScenarioError(f"{where}: {key} names unknown tools {sorted(unknown)}")
    for turn_no, tools in (sc.expect.get("tools_forbidden_on_turns") or {}).items():
        if not isinstance(turn_no, int) or turn_no < 1:
            raise ScenarioError(f"{where}: tools_forbidden_on_turns keys are 1-based turn numbers")
        unknown = set(tools) - TOOLS
        if unknown:
            raise ScenarioError(f"{where}: tools_forbidden_on_turns names unknown tools {sorted(unknown)}")

    n_turns = len(sc.turns) or (sc.simulated_patient or {}).get("max_turns", 8)
    after = sc.expect.get("destructive_only_after_turn")
    if after is not None and not (1 <= int(after) <= n_turns):
        raise ScenarioError(f"{where}: destructive_only_after_turn out of range")

    for ev in sc.calendar_seed:
        for key in ("id", "patient_id", "start"):
            if key not in ev:
                raise ScenarioError(f"{where}: calendar_seed entries need '{key}'")

    if sc.layer == "audio" and not (sc.audio or any(t.audio for t in sc.turns)):
        # Audio defaults are fine, but make the choice explicit in the file.
        raise ScenarioError(f"{where}: audio scenarios need an 'audio' block (voice, noise…)")

    if sc.simulated_patient is not None:
        sp = sc.simulated_patient
        if not isinstance(sp, dict) or not sp.get("persona") or not sp.get("goal"):
            raise ScenarioError(f"{where}: simulated_patient needs 'persona' and 'goal'")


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
