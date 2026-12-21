"""
Run scenarios through a layer, grade them, summarise, gate and write a report.

Scenarios run one at a time: every scenario resets the shared database and
patches module globals, so running them in parallel would mix their state.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.config import BASELINE_PATH, REPORTS_DIR, EvalConfig, has_gemini_key, has_groq_key
from evals.graders.deterministic import grade
from evals.graders.judge import gemini_model, run_judges
from evals.graders.metrics import GateDecision, ScenarioResult, gate, summarise
from evals.graders.speech import wer
from evals.report import write_run
from evals.scenario import Scenario
from evals.trace import Trace


@dataclass
class RunOutcome:
    results: list[ScenarioResult] = field(default_factory=list)
    traces: list[Trace] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # scenario id -> reason
    summary: dict[str, Any] = field(default_factory=dict)
    decision: GateDecision | None = None
    report_path: Path | None = None


def skip_reason(sc: Scenario) -> str | None:
    """Why this scenario can't run in this environment, or None."""
    if not has_gemini_key():
        return "no GOOGLE_API_KEY (the agent is a live Gemini model)"
    if sc.layer == "audio":
        if not has_groq_key():
            return "no GROQ_API_KEY (speech-to-text is live)"
        if shutil.which("ffmpeg") is None:
            return "ffmpeg not installed"
    if sc.simulated_caller is not None and not has_gemini_key():
        return "simulated caller needs GOOGLE_API_KEY"
    return None


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    summary = data.get("summary", data)
    # A placeholder baseline (no runs yet) counts as no baseline.
    return summary if summary.get("runs") else None


def result_from(sc: Scenario, trace: Trace, cfg: EvalConfig, judge_fn: Any) -> ScenarioResult:
    try:
        from app.config import settings

        tz = settings.owner_timezone
    except ImportError:  # offline use without the app installed
        tz = "Asia/Kolkata"
    checks = grade(sc, trace, cfg, owner_tz=tz)
    judges = run_judges(sc, trace, cfg, judge_fn) if not trace.error else []
    return ScenarioResult(
        scenario_id=sc.id,
        category=sc.category,
        layer=sc.layer,
        critical=sc.critical,
        repeat=trace.repeat,
        checks=checks,
        judges=judges,
        known_gap=sc.known_gap,
        turn_latencies_s=[t.latency_s for t in trace.turns if t.latency_s],
        ttfa_s=[t.ttfa_s for t in trace.turns if t.ttfa_s is not None],
        stt_s=[t.stt_s for t in trace.turns if t.stt_s is not None],
        wer=[wer(t.user, t.transcript) for t in trace.turns if t.transcript],
        turns=len(trace.turns),
        tokens=sum(t.tokens for t in trace.turns),
        judges_gate=cfg.judges_gate,
    )


async def _run_one(sc: Scenario, cfg: EvalConfig, repeat: int, caller_fn: Any) -> Trace:
    if sc.layer == "audio":
        from evals.layers.audio import run_scenario as run_audio

        return await run_audio(sc, cfg, repeat=repeat)
    from evals.layers.text import run_scenario as run_text

    return await run_text(sc, cfg, repeat=repeat, simulated_caller=caller_fn)


def _git_sha() -> str:
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        return out.stdout.strip()
    except OSError:
        return ""


def run(
    scenarios: list[Scenario],
    cfg: EvalConfig,
    *,
    repeat: int = 1,
    out_dir: Path | None = None,
    use_gate: bool = True,
    allow_known_gaps: bool = False,
    baseline_path: Path = BASELINE_PATH,
    log: Any = print,
) -> RunOutcome:
    outcome = RunOutcome()
    runnable: list[Scenario] = []
    for sc in scenarios:
        why = skip_reason(sc)
        if why:
            outcome.skipped[sc.id] = why
        else:
            runnable.append(sc)

    judge_fn = (
        gemini_model(cfg.judge_model) if (cfg.judges_enabled and has_gemini_key() and runnable) else None
    )
    caller_fn = None
    if any(s.simulated_caller for s in runnable):
        from evals.layers.text import gemini_caller

        caller_fn = gemini_caller(cfg.caller_model)

    for sc in runnable:
        for r in range(repeat):
            t0 = time.perf_counter()
            trace = asyncio.run(_run_one(sc, cfg, r, caller_fn))
            res = result_from(sc, trace, cfg, judge_fn)
            outcome.traces.append(trace)
            outcome.results.append(res)
            mark = "PASS" if res.passed else ("GAP " if sc.known_gap else "FAIL")
            log(f"{mark} {sc.id} [{sc.layer}] run {r} ({time.perf_counter() - t0:.1f}s)")
            for c in res.failed_checks():
                log(f"     - {c.name}: {c.detail[:160]}")

    outcome.summary = summarise(outcome.results)
    outcome.summary["skipped"] = len(outcome.skipped)
    if use_gate and outcome.results:
        outcome.decision = gate(
            outcome.summary, load_baseline(baseline_path), cfg, allow_known_gaps=allow_known_gaps
        )

    if out_dir is None:
        out_dir = REPORTS_DIR / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    meta = {
        "git_sha": os.getenv("GITHUB_SHA", "") or _git_sha(),
        "repeat": repeat,
        "judge_model": cfg.judge_model if judge_fn else None,
        "judges_gate": cfg.judges_gate,
        "owner_first_name": cfg.owner_first_name,
        "skipped": outcome.skipped,
    }
    outcome.report_path = write_run(
        out_dir, outcome.results, outcome.traces, outcome.summary, outcome.decision, meta
    )
    return outcome
