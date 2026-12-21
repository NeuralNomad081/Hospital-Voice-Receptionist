"""
stream_auth.py
Only the phone provider may open a media stream, and only it decides the caller's number.

  Exotel : the Voicebot URL is configured as  wss://<host>/ws?key=<CALL_STREAM_SECRET>.
           With the key, the `from` in Exotel's start event is trusted.
  Plivo  : the answer URL is configured as  https://<host>/plivo/answer?key=<CALL_STREAM_SECRET>.
           It mints a stream URL carrying `from`, an expiry and an HMAC signature;
           /ws trusts `from` only if the signature checks out.

With CALL_STREAM_SECRET unset, every stream is refused (fail closed).
"""

import hashlib
import hmac
import time

from app.config import settings

STREAM_URL_TTL_SECONDS = 120


def _secret() -> bytes:
    return settings.call_stream_secret.encode()


def key_ok(key: str | None) -> bool:
    return bool(settings.call_stream_secret) and hmac.compare_digest(key or "", settings.call_stream_secret)


def _sig(from_number: str, exp: str) -> str:
    return hmac.new(_secret(), f"{from_number}|{exp}".encode(), hashlib.sha256).hexdigest()


def sign_stream_params(from_number: str) -> dict[str, str]:
    exp = str(int(time.time()) + STREAM_URL_TTL_SECONDS)
    return {"from": from_number, "exp": exp, "sig": _sig(from_number, exp)}


def authorize_stream(provider: str, query: dict, data_from: str | None) -> tuple[bool, str | None]:
    """Return (allowed, trusted caller number)."""
    if not settings.call_stream_secret:
        return False, None
    if provider == "exotel":
        return (True, data_from) if key_ok(query.get("key")) else (False, None)
    if provider == "plivo":
        from_number, exp, sig = query.get("from", ""), query.get("exp", ""), query.get("sig", "")
        if not exp.isdigit() or int(exp) < time.time():
            return False, None
        if not hmac.compare_digest(sig, _sig(from_number, exp)):
            return False, None
        return True, from_number
    return False, None
