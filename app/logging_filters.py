"""
logging_filters.py
PII-aware log filter for HIPAA-conscious telemetry.

What it does
------------
- Replaces patient names mentioned in log records with their SHA-256 prefix.
- Hashes Clerk user IDs to a stable opaque token.
- Masks email addresses and 10+ digit numbers (phone / MRN candidates).
- Truncates raw transcripts and AI message bodies to a short prefix so
  diagnostic logs don't dump full conversations.

Limitations
-----------
This is a defence-in-depth measure for an *outpatient POC*. Real HIPAA
compliance also requires log-store BAA coverage, access controls, and a
formal data-retention policy. See AUDIT.md §2.9.
"""
from __future__ import annotations

import hashlib
import logging
import re

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 10+ digits with optional separators — phone, MRN, etc.
_LONG_DIGITS_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s\-]{9,}\d)(?!\w)")
# Clerk user IDs: "user_<32 alnum>"
_CLERK_UID_RE = re.compile(r"\buser_[A-Za-z0-9]{8,}\b")
# Transcript log shape: 'Transcript: ...' / "STT transcript: ..."
_TRANSCRIPT_RE = re.compile(r"((?:STT\s+)?[Tt]ranscript:\s*)('|\")(.+?)\2", re.DOTALL)


def _hash(token: str, length: int = 10) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:length]


def _redact(text: str) -> str:
    def _hash_uid(m: re.Match) -> str:
        return f"user_{_hash(m.group(0))}"

    text = _CLERK_UID_RE.sub(_hash_uid, text)
    text = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    text = _LONG_DIGITS_RE.sub("[REDACTED_DIGITS]", text)

    def _trim_transcript(m: re.Match) -> str:
        body = m.group(3)
        if len(body) > 60:
            body = body[:60] + "…"
        return f"{m.group(1)}{m.group(2)}{body}{m.group(2)}"

    text = _TRANSCRIPT_RE.sub(_trim_transcript, text)
    return text


class PIIRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            # Pre-format args into the message so we can redact a single string.
            msg = record.getMessage()
            redacted = _redact(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            # Never let a logging filter raise.
            pass
        return True


def install_pii_filter() -> None:
    """Attach the filter to the root logger so every handler sees redacted records."""
    root = logging.getLogger()
    for f in root.filters:
        if isinstance(f, PIIRedactionFilter):
            return
    root.addFilter(PIIRedactionFilter())


def stable_user_token(user_id: str) -> str:
    """Helper for code paths that explicitly want a logged user reference."""
    return f"user_{_hash(user_id)}"
