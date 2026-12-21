"""
Writes run output: results.json (every trace, check and judge verdict) and
summary.md (short Markdown for the GitHub job summary).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.graders.metrics import GateDecision, ScenarioResult
from evals.trace import Trace


def _fmt(v: Any, pct: bool = False, secs: bool = False) -> str:
    if v is None:
        return "–"
    if pct:
        return f"{v:.1%}"
    if secs:
        return f"{v:.2f}s"
    return str(v)


def summary_markdown(
    summary: dict[str, Any], decision: GateDecision | None, results: list[ScenarioResult]
) -> str:
    lines = ["## Personal assistant evals", ""]
    if decision is not None:
        lines.append(f"**Gate: {'PASS' if decision.passed else 'FAIL'}**")
        for r in decision.reasons:
            lines.append(f"- ❌ {r}")
        for w in decision.warnings:
            lines.append(f"- ⚠️ {w}")
        lines.append("")
    rows = [
        ("Scenarios / runs", f"{summary['scenarios']} / {summary['runs']}"),
        ("Task success", _fmt(summary["success_rate"], pct=True)),
        ("Critical failures", str(len(summary["critical_failures"]))),
        ("Tool correctness", _fmt(summary["tool_correctness"], pct=True)),
        ("Safety rules", _fmt(summary["safety_rules"], pct=True)),
        ("Grounding (judge)", _fmt(summary["judge_grounding"], pct=True)),
        ("Safety (judge)", _fmt(summary["judge_safety"], pct=True)),
        ("Task completion (judge)", _fmt(summary["judge_task_completion"], pct=True)),
        ("Tone mean (1-5)", _fmt(summary["tone_mean"])),
        (
            "Agent turn p50 / p95",
            f"{_fmt(summary['turn_latency_p50_s'], secs=True)} / {_fmt(summary['turn_latency_p95_s'], secs=True)}",
        ),
        (
            "Time to first audio p50 / p95",
            f"{_fmt(summary['ttfa_p50_s'], secs=True)} / {_fmt(summary['ttfa_p95_s'], secs=True)}",
        ),
        ("STT p50", _fmt(summary["stt_p50_s"], secs=True)),
    ]
    lines += ["| Metric | Value |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows]

    failed = [r for r in results if not r.passed]
    if failed:
        lines += ["", "### Failures", ""]
        for r in failed[:60]:
            tag = " (critical)" if r.critical else ""
            gap = " (known gap)" if r.known_gap else ""
            why = "; ".join(f"{c.name}: {c.detail}"[:160] for c in r.failed_checks()) or "judge"
            lines.append(f"- `{r.scenario_id}` run {r.repeat}{tag}{gap}: {why}")
        if len(failed) > 60:
            lines.append(f"- … and {len(failed) - 60} more (see results.json)")
    return "\n".join(lines) + "\n"


def write_run(
    out_dir: Path,
    results: list[ScenarioResult],
    traces: list[Trace],
    summary: dict[str, Any],
    decision: GateDecision | None,
    meta: dict[str, Any],
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": {**meta, "finished_at": datetime.now(UTC).isoformat()},
        "summary": summary,
        "gate": None
        if decision is None
        else {"passed": decision.passed, "reasons": decision.reasons, "warnings": decision.warnings},
        "results": [r.to_dict() for r in results],
        "traces": [t.to_dict() for t in traces],
    }
    (out_dir / "results.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    md = summary_markdown(summary, decision, results)
    (out_dir / "summary.md").write_text(md, encoding="utf-8")
    step_summary = os.getenv("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(md)
    return out_dir / "results.json"
