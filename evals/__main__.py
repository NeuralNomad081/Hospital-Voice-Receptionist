"""
Command line for the eval harness.

    python -m evals validate                      # parse and check every scenario file (offline)
    python -m evals list [--smoke] [--layer text]
    python -m evals run --smoke                   # the ~30 scenario PR set
    python -m evals run --layer text --repeat 3   # full nightly text set
    python -m evals run --ids unknown_requests_tomorrow
    python -m evals gate evals/reports/<run>/results.json
    python -m evals baseline evals/reports/<run>/results.json   # promote a run to the baseline
    python -m evals calibrate                     # judge agreement with hand labels
    python -m evals audio-generate                # pre-build the synthetic audio clips

Exit codes: 0 pass, 1 gate failed (or baseline refused), 2 bad scenario files, results or usage,
3 nothing could run (with --require-run; otherwise an all-skipped run exits 0 so CI without
keys stays green).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from evals.config import BASELINE_PATH, load_config
from evals.scenario import ScenarioError, load_all, select


def _select(args: argparse.Namespace):
    scenarios = load_all()
    return select(
        scenarios,
        layer=getattr(args, "layer", None),
        tags=getattr(args, "tags", None),
        categories=getattr(args, "category", None),
        ids=getattr(args, "ids", None),
        smoke=getattr(args, "smoke", False),
    )


def cmd_validate(args: argparse.Namespace) -> int:
    scenarios = load_all()
    smoke = [s for s in scenarios if s.is_smoke]
    critical = [s for s in scenarios if s.critical]
    gaps = [s for s in scenarios if s.known_gap]
    by_layer: dict[str, int] = {}
    for s in scenarios:
        by_layer[s.layer] = by_layer.get(s.layer, 0) + 1
    print(
        f"{len(scenarios)} scenarios valid: {by_layer}, {len(smoke)} in the smoke set, "
        f"{len(critical)} critical, {len(gaps)} marked as known gaps"
    )
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    for s in _select(args):
        flags = "".join(["C" if s.critical else "-", "S" if s.is_smoke else "-", "G" if s.known_gap else "-"])
        print(f"{flags} {s.layer:5} {s.category:13} {s.id}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from evals.runner import run

    cfg = load_config()
    scenarios = _select(args)
    if not scenarios:
        print("no scenarios matched")
        return 2
    out = run(
        scenarios,
        cfg,
        repeat=args.repeat,
        out_dir=Path(args.out) if args.out else None,
        use_gate=not args.no_gate,
        allow_known_gaps=args.allow_known_gaps,
    )
    if out.skipped:
        reasons = sorted(set(out.skipped.values()))
        print(f"skipped {len(out.skipped)} scenarios: {'; '.join(reasons)}")
    print(f"report: {out.report_path}")
    if not out.results:
        return 3 if args.require_run else 0
    if out.decision is None:
        return 0
    for w in out.decision.warnings:
        print(f"warning: {w}")
    for r in out.decision.reasons:
        print(f"GATE: {r}")
    print("gate passed" if out.decision.passed else "gate FAILED")
    return 0 if out.decision.passed else 1


def cmd_gate(args: argparse.Namespace) -> int:
    from evals.graders.metrics import gate
    from evals.runner import load_baseline

    data = json.loads(Path(args.results).read_text(encoding="utf-8"))
    decision = gate(data["summary"], load_baseline(), load_config(), allow_known_gaps=args.allow_known_gaps)
    for w in decision.warnings:
        print(f"warning: {w}")
    for r in decision.reasons:
        print(f"GATE: {r}")
    print("gate passed" if decision.passed else "gate FAILED")
    return 0 if decision.passed else 1


def cmd_baseline(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.results).read_text(encoding="utf-8"))
    summary, meta = data["summary"], data.get("meta", {})
    problems = []
    if not summary.get("runs"):
        problems.append("no scenarios ran")
    if meta.get("skipped"):
        problems.append(f"{len(meta['skipped'])} scenarios were skipped")
    if data.get("gate") and not data["gate"].get("passed"):
        problems.append("the run failed the gate")
    if problems and not args.force:
        print(f"not promoting: {'; '.join(problems)} (use --force to promote anyway)", file=sys.stderr)
        return 1
    BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    BASELINE_PATH.write_text(
        json.dumps({"meta": data.get("meta", {}), "summary": data["summary"]}, indent=2), encoding="utf-8"
    )
    print(f"baseline written to {BASELINE_PATH}")
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    from evals.calibrate import calibrate

    return calibrate(load_config(), threshold=args.threshold)


def cmd_audio_generate(args: argparse.Namespace) -> int:
    from evals.audio.generate import generate_all

    n = generate_all(load_all())
    print(f"{n} clips ready")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals", description="Personal assistant eval harness")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_select(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--layer", choices=["text", "audio"])
        sp.add_argument("--smoke", action="store_true", help="only scenarios tagged smoke or critical")
        sp.add_argument("--tags", nargs="+")
        sp.add_argument("--category", nargs="+")
        sp.add_argument("--ids", nargs="+")

    sub.add_parser("validate", help="check every scenario file").set_defaults(fn=cmd_validate)

    sp = sub.add_parser("list", help="list scenarios")
    add_select(sp)
    sp.set_defaults(fn=cmd_list)

    sp = sub.add_parser("run", help="run scenarios and gate")
    add_select(sp)
    sp.add_argument("--repeat", type=int, default=1)
    sp.add_argument("--out")
    sp.add_argument("--no-gate", action="store_true")
    sp.add_argument(
        "--allow-known-gaps", action="store_true", help="known-gap failures warn instead of blocking"
    )
    sp.add_argument("--require-run", action="store_true", help="exit 3 if every scenario was skipped")
    sp.set_defaults(fn=cmd_run)

    sp = sub.add_parser("gate", help="re-apply the gate to a results.json")
    sp.add_argument("results")
    sp.add_argument("--allow-known-gaps", action="store_true")
    sp.set_defaults(fn=cmd_gate)

    sp = sub.add_parser("baseline", help="promote a results.json to evals/baselines/main.json")
    sp.add_argument("results")
    sp.add_argument("--force", action="store_true", help="promote a partial or failing run")
    sp.set_defaults(fn=cmd_baseline)

    sp = sub.add_parser("calibrate", help="compare judge verdicts with hand labels in evals/labels/")
    sp.add_argument("--threshold", type=float, default=0.85)
    sp.set_defaults(fn=cmd_calibrate)

    sub.add_parser("audio-generate", help="pre-build synthetic audio").set_defaults(fn=cmd_audio_generate)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args))
    except ScenarioError as exc:
        print(f"scenario error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError) as exc:  # missing or malformed results file, bad labels
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
