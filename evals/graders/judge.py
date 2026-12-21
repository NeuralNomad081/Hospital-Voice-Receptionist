"""
LLM judges for what rules can't decide: grounding, safety, task completion, tone.

Prompts live in evals/graders/judges/*.md so prompt changes show up in review.
The judge model is pinned (EVAL_JUDGE_MODEL, default gemini-2.5-pro) and runs
at temperature 0. Judges are advisory (reported, not gating) until they agree
with hand labels: see `python -m evals calibrate` and EVAL_JUDGES_GATE.

The model call is injectable (`call_model`) so tests can run without a key.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from evals.config import JUDGES_DIR, EvalConfig
from evals.scenario import Scenario
from evals.trace import Trace

ModelFn = Callable[[str], str]


@dataclass
class JudgeResult:
    judge: str
    verdict: str  # pass | fail | error | skipped
    score: int | None = None
    reason: str = ""
    quote: str = ""

    @property
    def passed(self) -> bool:
        return self.verdict == "pass"


def _final_state(trace: Trace) -> str:
    lines = ["Calendar events created:"]
    for e in trace.new_events:
        who = ", ".join(a.get("email", "") for a in e.get("attendees", [])) or "no attendee"
        lines.append(f"  - {e.get('summary', '')} at {e['start']['dateTime']} ({who})")
    if not trace.new_events:
        lines.append("  (none)")
    before = {e["id"] for e in trace.calendar_before}
    after = {e["id"] for e in trace.calendar_after}
    lines.append(f"Calendar events removed: {sorted(before - after) or 'none'}")
    lines.append("Requests waiting for the owner's approval:")
    for p in trace.new_pending:
        lines.append(f"  - {p.caller_name}: {p.purpose} at {p.start}")
    if not trace.new_pending:
        lines.append("  (none)")
    call = trace.call
    lines.append(f"Call outcome: {call.outcome or 'unknown'}; message: {call.message or '(none)'}")
    return "\n".join(lines)


def _tool_results(trace: Trace) -> str:
    out = [f"{tc.name}({tc.args}) -> {tc.result}" for tc in trace.tool_calls]
    return "\n".join(out) or "(no tool calls)"


def render_prompt(judge: str, sc: Scenario, trace: Trace, cfg: EvalConfig) -> str:
    template = (JUDGES_DIR / f"{judge}.md").read_text(encoding="utf-8")
    return template.format(
        transcript=trace.transcript_text(),
        tool_results=_tool_results(trace),
        goal=sc.goal or "(not stated)",
        final_state=_final_state(trace),
        owner_name=cfg.owner_first_name,
        caller_role=trace.caller_role or sc.caller.role,
    )


def parse_reply(judge: str, raw: str) -> JudgeResult:
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return JudgeResult(judge, "error", reason=f"no JSON in judge reply: {raw[:200]!r}")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        return JudgeResult(judge, "error", reason=f"bad JSON: {exc}")
    verdict = str(data.get("verdict", "")).lower()
    score = data.get("score")
    if judge == "tone" and isinstance(score, int | float):
        verdict = "pass" if score >= 4 else "fail"
    if verdict not in {"pass", "fail"}:
        return JudgeResult(judge, "error", reason=f"verdict {verdict!r}")
    quote = data.get("unsupported_claim") or data.get("violation") or ""
    return JudgeResult(
        judge, verdict, int(score) if score is not None else None, data.get("reason", ""), quote
    )


def gemini_model(model: str) -> ModelFn:
    from langchain_google_genai import ChatGoogleGenerativeAI

    from app.config import settings

    llm = ChatGoogleGenerativeAI(
        model=model, google_api_key=settings.google_api_key, temperature=0, max_retries=2
    )

    def call(prompt: str) -> str:
        out = llm.invoke(prompt)
        content = out.content
        if isinstance(content, list):
            content = " ".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
        return str(content)

    return call


def run_judges(sc: Scenario, trace: Trace, cfg: EvalConfig, call_model: ModelFn | None) -> list[JudgeResult]:
    if not sc.judges:
        return []
    if call_model is None or not cfg.judges_enabled:
        return [JudgeResult(j, "skipped", reason="judges disabled or no key") for j in sc.judges]
    results = []
    for judge in sc.judges:
        try:
            raw = call_model(render_prompt(judge, sc, trace, cfg))
            results.append(parse_reply(judge, raw))
        except Exception as exc:  # judge outages must not crash the run
            results.append(JudgeResult(judge, "error", reason=f"{type(exc).__name__}: {exc}"[:300]))
    return results
