"""Shared rate-limit instance for FastAPI routes."""

from fastapi import Request
from slowapi import Limiter
from slowapi.util import get_remote_address


def rate_limit_key(request: Request) -> str:
    """
    Prefer per-user keying via the JWT prefix when present.
    Fall back to remote IP for unauthenticated traffic (e.g. preflight, /healthz).
    """
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return f"jwt:{auth[7:39]}"
    return get_remote_address(request)


limiter = Limiter(key_func=rate_limit_key, default_limits=[])
