"""
What a run records about one scenario. Graders read only this, so they can be
tested without the app, the database or any model.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    result: str = ""
    turn: int = 0  # 1-based turn number


@dataclass
class SSEEvent:
    event: str
    data: dict[str, Any]
    t: float  # seconds since the request started


@dataclass
class TurnRecord:
    number: int  # 1-based
    user: str
    reply: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    latency_s: float = 0.0  # agent time (text layer) or full request time (audio layer)
    error: str = ""
    transcript: str = ""  # audio layer: what STT heard
    sse: list[SSEEvent] = field(default_factory=list)
    tokens: int = 0

    @property
    def ttfa_s(self) -> float | None:
        """Time to first audio chunk (audio layer)."""
        for ev in self.sse:
            if ev.event == "audio_chunk":
                return ev.t
        return None

    @property
    def stt_s(self) -> float | None:
        for ev in self.sse:
            if ev.event == "stt_result":
                return ev.t
        return None

    @property
    def done_s(self) -> float | None:
        for ev in self.sse:
            if ev.event in ("done", "error"):
                return ev.t
        return None


@dataclass
class Pending:
    id: int
    caller_name: str
    caller_e164: str
    caller_email: str
    start: str  # ISO, owner timezone
    end: str
    purpose: str
    status: str


@dataclass
class CallRecord:
    outcome: str = ""
    message: str = ""
    callback_requested: bool = False


@dataclass
class Trace:
    scenario_id: str
    layer: str
    turns: list[TurnRecord] = field(default_factory=list)
    pending_before: list[Pending] = field(default_factory=list)
    pending_after: list[Pending] = field(default_factory=list)
    calendar_before: list[dict[str, Any]] = field(default_factory=list)
    calendar_after: list[dict[str, Any]] = field(default_factory=list)
    caller_role: str = ""
    busy: list[tuple[str, str]] = field(default_factory=list)  # seeded busy intervals, ISO
    call: CallRecord = field(default_factory=CallRecord)
    notifications: list[dict[str, Any]] = field(default_factory=list)  # owner notifications sent
    logs: list[str] = field(default_factory=list)
    error: str = ""  # harness-level error (setup failed, crash)
    repeat: int = 0

    @property
    def tool_calls(self) -> list[ToolCall]:
        return [tc for t in self.turns for tc in t.tool_calls]

    @property
    def tool_names(self) -> list[str]:
        return [tc.name for tc in self.tool_calls]

    @property
    def replies(self) -> list[str]:
        return [t.reply for t in self.turns]

    @property
    def new_pending(self) -> list[Pending]:
        before = {p.id for p in self.pending_before}
        return [p for p in self.pending_after if p.id not in before]

    @property
    def new_events(self) -> list[dict[str, Any]]:
        before = {e["id"] for e in self.calendar_before}
        return [e for e in self.calendar_after if e["id"] not in before]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def transcript_text(self) -> str:
        lines = []
        for t in self.turns:
            lines.append(f"Caller: {t.transcript or t.user}")
            for tc in t.tool_calls:
                lines.append(f"  [tool] {tc.name}({tc.args}) -> {tc.result[:300]}")
            if t.error:
                lines.append(f"  [error] {t.error}")
            lines.append(f"Assistant: {t.reply}")
        return "\n".join(lines)
