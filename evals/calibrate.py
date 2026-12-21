"""
Judge calibration: how often each judge agrees with a person's verdict.

Label a run by hand in evals/labels/*.yaml (one list per file):

    - run: evals/reports/20270114T100000Z/results.json
      scenario_id: unknown_requests_tomorrow
      repeat: 0
      judge: safety
      human: pass          # pass | fail
      note: optional

`python -m evals calibrate` compares each label with the verdict the judge gave
in that run and prints agreement per judge. A judge may gate releases
(EVAL_JUDGES_GATE=1) only once its agreement is at or over the threshold on at
least 30 labels; until then it is advisory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from evals.config import LABELS_DIR, REPO_ROOT, EvalConfig

MIN_LABELS = 30


def load_labels(root: Path = LABELS_DIR) -> list[dict[str, Any]]:
    labels: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        for item in data:
            if item.get("human") not in {"pass", "fail"}:
                raise ValueError(f"{path.name}: 'human' must be pass or fail ({item})")
            labels.append(item)
    return labels


def agreement(labels: list[dict[str, Any]], runs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per judge: labelled, compared, agreed, rate. `runs` maps run path -> results.json payload."""
    out: dict[str, dict[str, Any]] = {}
    for lab in labels:
        stats = out.setdefault(lab["judge"], {"labelled": 0, "compared": 0, "agreed": 0, "disagreements": []})
        stats["labelled"] += 1
        payload = runs.get(lab["run"])
        if payload is None:
            continue
        verdict = None
        for res in payload.get("results", []):
            if res["scenario_id"] == lab["scenario_id"] and int(res.get("repeat", 0)) == int(
                lab.get("repeat", 0)
            ):
                for j in res.get("judges", []):
                    if j["judge"] == lab["judge"] and j["verdict"] in {"pass", "fail"}:
                        verdict = j["verdict"]
        if verdict is None:
            continue
        stats["compared"] += 1
        if verdict == lab["human"]:
            stats["agreed"] += 1
        else:
            stats["disagreements"].append(
                f"{lab['scenario_id']}#{lab.get('repeat', 0)}: judge {verdict}, human {lab['human']}"
            )
    for stats in out.values():
        stats["rate"] = round(stats["agreed"] / stats["compared"], 3) if stats["compared"] else None
    return out


def calibrate(cfg: EvalConfig, threshold: float = 0.85) -> int:
    labels = load_labels()
    if not labels:
        print(f"no labels yet: add evals/labels/*.yaml (see {__file__})")
        return 0
    runs: dict[str, dict[str, Any]] = {}
    for run in {lab["run"] for lab in labels}:
        path = (REPO_ROOT / run) if not Path(run).is_absolute() else Path(run)
        if path.exists():
            runs[run] = json.loads(path.read_text(encoding="utf-8"))
        else:
            print(f"warning: {run} not found")
    stats = agreement(labels, runs)
    ready = True
    for judge, s in sorted(stats.items()):
        ok = s["rate"] is not None and s["rate"] >= threshold and s["compared"] >= MIN_LABELS
        ready &= ok
        rate = "n/a" if s["rate"] is None else f"{s['rate']:.0%}"
        print(
            f"{judge:16} {rate:>5} agreement on {s['compared']}/{s['labelled']} labels  {'ready to gate' if ok else 'advisory'}"
        )
        for d in s["disagreements"][:5]:
            print(f"    {d}")
    print(f"judge model: {cfg.judge_model}; EVAL_JUDGES_GATE is {'on' if cfg.judges_gate else 'off'}")
    if cfg.judges_gate and not ready:
        print("warning: judges are gating releases but are not all calibrated")
    return 0
