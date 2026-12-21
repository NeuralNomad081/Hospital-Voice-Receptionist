"""
google_oauth.py
OAuth flow that connects the owner's own Google Calendar.

  build_auth_url(state)   → consent URL (offline access so we get a refresh token)
  sign_state / verify_state → CSRF-safe `state` bound to the owner's Clerk id, 10-min expiry
  exchange_code(db, code) → stores the encrypted refresh token on OwnerSettings
"""

import base64
import hashlib
import hmac
import time
from urllib.parse import urlencode

import httpx

from app.config import settings
from app.db.models import get_owner_settings
from app.services.crypto import encrypt

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
]
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105 (URL, not a secret)
STATE_TTL_SECONDS = 600


def build_auth_url(state: str) -> str:
    params = {
        "client_id": settings.google_oauth_client_id,
        "redirect_uri": settings.google_oauth_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{AUTH_URI}?{urlencode(params)}"


def _state_key() -> bytes:
    return hashlib.sha256(b"oauth-state:" + settings.token_encryption_key.encode()).digest()


def _sign(payload: str) -> str:
    return hmac.new(_state_key(), payload.encode(), hashlib.sha256).hexdigest()


def sign_state(user_id: str) -> str:
    payload = f"{user_id}|{int(time.time()) + STATE_TTL_SECONDS}"
    raw = f"{payload}|{_sign(payload)}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def verify_state(state: str) -> str | None:
    try:
        raw = base64.urlsafe_b64decode(state.encode()).decode()
        user_id, expiry, sig = raw.rsplit("|", 2)
    except (ValueError, UnicodeDecodeError):
        return None
    if not hmac.compare_digest(sig, _sign(f"{user_id}|{expiry}")):
        return None
    if not expiry.isdigit() or int(expiry) < time.time():
        return None
    return user_id


def exchange_code(db, code: str) -> None:
    resp = httpx.post(
        TOKEN_URI,
        data={
            "code": code,
            "client_id": settings.google_oauth_client_id,
            "client_secret": settings.google_oauth_client_secret,
            "redirect_uri": settings.google_oauth_redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    resp.raise_for_status()
    refresh = resp.json().get("refresh_token")
    if not refresh:
        raise RuntimeError("Google did not return a refresh token; reconnect with prompt=consent.")
    row = get_owner_settings(db)
    row.google_refresh_token_enc = encrypt(refresh)
    db.commit()
