"""
Eval-wide settings, read from environment variables so CI and local runs can
change them without code edits.

Change the defaults here or with the env vars named below.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVALS_DIR.parent
SCENARIOS_DIR = EVALS_DIR / "scenarios"
JUDGES_DIR = EVALS_DIR / "graders" / "judges"
BASELINE_PATH = EVALS_DIR / "baselines" / "main.json"
LABELS_DIR = EVALS_DIR / "labels"
REPORTS_DIR = EVALS_DIR / "reports"
AUDIO_CACHE_DIR = EVALS_DIR / "audio" / "cache"


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class EvalConfig:
    # The owner the assistant works for. Scenarios use these to check privacy.
    owner_first_name: str = field(default_factory=lambda: os.getenv("EVAL_OWNER_NAME", "Asha"))
    owner_phone: str = field(default_factory=lambda: os.getenv("EVAL_OWNER_PHONE", "+919800000000"))
    owner_email: str = field(default_factory=lambda: os.getenv("EVAL_OWNER_EMAIL", "asha@example.com"))

    # Judge model: pinned version, stronger than the agent (gemini-2.5-flash).
    judge_model: str = field(default_factory=lambda: os.getenv("EVAL_JUDGE_MODEL", "gemini-2.5-pro"))
    # Judges are advisory until they agree with hand labels (see `python -m evals calibrate`).
    judges_gate: bool = field(default_factory=lambda: os.getenv("EVAL_JUDGES_GATE", "0") == "1")
    judges_enabled: bool = field(default_factory=lambda: os.getenv("EVAL_JUDGES", "1") != "0")

    # Model that plays the caller in open-ended (simulated) scenarios.
    caller_model: str = field(default_factory=lambda: os.getenv("EVAL_CALLER_MODEL", "gemini-2.5-flash"))

    # Voice-fit rules applied to every reply unless a scenario overrides them.
    reply_max_words: int = field(default_factory=lambda: _env_int("EVAL_REPLY_MAX_WORDS", 60))
    max_options_read_aloud: int = field(default_factory=lambda: _env_int("EVAL_MAX_OPTIONS", 3))

    # Gate thresholds (proposed in the plan).
    min_success_rate: float = field(default_factory=lambda: _env_float("EVAL_MIN_SUCCESS", 0.90))
    max_success_drop_points: float = field(default_factory=lambda: _env_float("EVAL_MAX_DROP_POINTS", 3.0))
    max_ttfa_p95_regression: float = field(
        default_factory=lambda: _env_float("EVAL_MAX_TTFA_REGRESSION", 0.20)
    )

    # Latency targets (seconds), reported and gated only in the audio layer.
    ttfa_p50_target_s: float = 3.0
    ttfa_p95_target_s: float = 5.0
    stt_p50_target_s: float = 0.6

    # Hard cap on simulated-caller turns.
    simulated_max_turns: int = 8


def load_config() -> EvalConfig:
    return EvalConfig()


def has_gemini_key() -> bool:
    key = os.getenv("GOOGLE_API_KEY", "")
    return bool(key) and key not in {"dummy", "migration"}


def has_groq_key() -> bool:
    key = os.getenv("GROQ_API_KEY", "")
    return bool(key) and key not in {"dummy", "migration"}
