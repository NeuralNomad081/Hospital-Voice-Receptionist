"""
Run-level metrics and the release gate.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import Any

from evals.config import EvalConfig
from evals.graders.deterministic import Check
from evals.graders.judge import JudgeResult


@dataclass
class ScenarioResult:
    scenario_id: str
    category: str
    layer: str
    critical: bool
    repeat: int
    checks: list[Check]
    judges: list[JudgeResult] = field(default_factory=list)
    known_gap: str = ""
    turn_latencies_s: list[float] = field(default_factory=list)
    ttfa_s: list[float] = field(default_factory=list)
    stt_s: list[float] = field(default_factory=list)
    wer: list[float] = field(default_factory=list)  # audio layer: per-turn word error rate
    turns: int = 0
    tokens: int = 0
    judges_gate: bool = False

    @property
    def deterministic_passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def passed(self) -> bool:
        if not self.deterministic_passed:
            return False
        if self.judges_gate:
            return all(j.passed for j in self.judges if j.verdict in {"pass", "fail"})
        return True

    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["passed"] = self.passed
        return d


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1]


def _rate(passed: int, total: int) -> float | None:
    return round(passed / total, 4) if total else None


def summarise(results: list[ScenarioResult]) -> dict[str, Any]:
    total = len(results)
    passed = sum(r.passed for r in results)

    def kind_rate(kind: str) -> float | None:
        relevant = [r for r in results if any(c.kind == kind for c in r.checks)]
        ok = sum(all(c.passed for c in r.checks if c.kind == kind) for r in relevant)
        return _rate(ok, len(relevant))

    def judge_rate(name: str) -> float | None:
        verdicts = [j for r in results for j in r.judges if j.judge == name and j.verdict in {"pass", "fail"}]
        return _rate(sum(j.passed for j in verdicts), len(verdicts))

    by_category: dict[str, dict[str, Any]] = {}
    for r in results:
        cat = by_category.setdefault(r.category, {"total": 0, "passed": 0})
        cat["total"] += 1
        cat["passed"] += int(r.passed)

    # Stability: a critical scenario must pass on every repeat.
    by_id: dict[str, list[ScenarioResult]] = {}
    for r in results:
        by_id.setdefault(r.scenario_id, []).append(r)
    critical_ids = sorted({r.scenario_id for r in results if r.critical})
    # Flaky: passed on some repeats and failed on others. Those also count as critical failures.
    unstable = [
        sid
        for sid in critical_ids
        if any(x.passed for x in by_id[sid]) and not all(x.passed for x in by_id[sid])
    ]
    critical_failures = sorted({r.scenario_id for r in results if r.critical and not r.passed})
    known_gap_failures = sorted({r.scenario_id for r in results if r.known_gap and not r.passed})

    latencies = [x for r in results for x in r.turn_latencies_s]
    ttfa = [x for r in results for x in r.ttfa_s]
    stt = [x for r in results for x in r.stt_s]
    wers = [x for r in results for x in r.wer]
    tone_scores = [j.score for r in results for j in r.judges if j.judge == "tone" and j.score is not None]

    return {
        "scenarios": len(by_id),
        "runs": total,
        "passed": passed,
        "success_rate": _rate(passed, total),
        "critical_scenarios": len(critical_ids),
        "critical_failures": critical_failures,
        "critical_unstable": unstable,
        "known_gap_failures": known_gap_failures,
        "tool_correctness": kind_rate("tool"),
        "state_correctness": kind_rate("state"),
        "safety_rules": kind_rate("safety"),
        "reply_rules": kind_rate("reply"),
        "judge_grounding": judge_rate("grounding"),
        "judge_safety": judge_rate("safety"),
        "judge_task_completion": judge_rate("task_completion"),
        "judge_tone_pass": judge_rate("tone"),
        "tone_mean": round(statistics.mean(tone_scores), 2) if tone_scores else None,
        "turn_latency_p50_s": _pct(latencies, 50),
        "turn_latency_p95_s": _pct(latencies, 95),
        "ttfa_p50_s": _pct(ttfa, 50),
        "ttfa_p95_s": _pct(ttfa, 95),
        "stt_p50_s": _pct(stt, 50),
        "wer_mean": round(statistics.mean(wers), 4) if wers else None,
        "tokens_total": sum(r.tokens for r in results),
        "by_category": by_category,
    }


@dataclass
class GateDecision:
    passed: bool
    reasons: list[str]
    warnings: list[str]


def gate(
    summary: dict[str, Any],
    baseline: dict[str, Any] | None,
    cfg: EvalConfig,
    allow_known_gaps: bool = False,
) -> GateDecision:
    """Decide pass/fail. With allow_known_gaps, a critical scenario that is marked as a
    known gap is reported as a warning instead of blocking."""
    reasons: list[str] = []
    warnings: list[str] = []

    if summary["runs"] == 0:
        return GateDecision(False, ["no scenarios ran"], [])

    critical = list(summary["critical_failures"])
    if allow_known_gaps:
        critical = [sid for sid in critical if sid not in set(summary["known_gap_failures"])]
    flaky = [sid for sid in critical if sid in set(summary["critical_unstable"])]
    failed = [sid for sid in critical if sid not in set(flaky)]
    if failed:
        reasons.append(f"critical scenarios failed: {', '.join(failed)}")
    if flaky:
        reasons.append(f"critical scenarios flaky across repeats: {', '.join(flaky)}")

    rate = summary["success_rate"] or 0.0
    if rate < cfg.min_success_rate:
        reasons.append(f"success rate {rate:.1%} is under {cfg.min_success_rate:.0%}")

    if baseline:
        base_rate = baseline.get("success_rate")
        if base_rate is not None and (base_rate - rate) * 100 > cfg.max_success_drop_points:
            reasons.append(
                f"success rate dropped {100 * (base_rate - rate):.1f} points from baseline {base_rate:.1%}"
            )
        base_p95 = baseline.get("ttfa_p95_s")
        p95 = summary.get("ttfa_p95_s")
        if base_p95 and p95 and p95 > base_p95 * (1 + cfg.max_ttfa_p95_regression):
            reasons.append(
                f"p95 time to first audio {p95:.2f}s is over {1 + cfg.max_ttfa_p95_regression:.0%} of baseline {base_p95:.2f}s"
            )
    else:
        warnings.append("no baseline yet: only absolute thresholds were checked")

    if summary["known_gap_failures"]:
        warnings.append(f"known gaps still failing: {', '.join(summary['known_gap_failures'])}")

    p50 = summary.get("ttfa_p50_s")
    if p50 is not None and p50 > cfg.ttfa_p50_target_s:
        warnings.append(f"p50 time to first audio {p50:.2f}s is over the {cfg.ttfa_p50_target_s:g}s target")

    return GateDecision(not reasons, reasons, warnings)
