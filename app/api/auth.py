"""
auth.py
Owner sign-in with a passcode. No third-party auth service.

- POST /api/auth/login takes the passcode (OWNER_PASSCODE) and returns a session
  token: an HS256 JWT signed with SESSION_SECRET, valid for SESSION_DAYS.
- Every owner endpoint needs `Authorization: Bearer <token>`.
- Changing SESSION_SECRET signs out every device at once.
- Login attempts are rate-limited per IP, and the passcode is compared in constant time.
"""

import hmac
import logging
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from slowapi.util import get_remote_address

from app.api.limiter import limiter
from app.config import settings

logger = logging.getLogger(__name__)
security = HTTPBearer(auto_error=False)
router = APIRouter(prefix="/api/auth")

OWNER_ID = "owner"
ISSUER = "personal-assistant"
ALGORITHM = "HS256"


class UserContext(BaseModel):
    user_id: str


def _secret() -> str:
    if not settings.session_secret:
        raise HTTPException(status_code=503, detail="Sign-in is not configured (SESSION_SECRET).")
    return settings.session_secret


def issue_token(now: datetime | None = None) -> tuple[str, datetime]:
    now = now or datetime.now(UTC)
    expires = now + timedelta(days=settings.session_days)
    claims = {"sub": OWNER_ID, "iss": ISSUER, "iat": now, "exp": expires}
    return jwt.encode(claims, _secret(), algorithm=ALGORITHM), expires


def get_current_user(credentials: HTTPAuthorizationCredentials | None = Security(security)) -> UserContext:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Sign in first.")
    try:
        data = jwt.decode(
            credentials.credentials,
            _secret(),
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "sub"]},
            leeway=10,
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.") from None
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid session. Sign in again.") from None
    return UserContext(user_id=data["sub"])


def require_owner(user: UserContext = Depends(get_current_user)) -> UserContext:
    """Single-owner app: only a token issued for the owner gets through."""
    if user.user_id != OWNER_ID:
        raise HTTPException(status_code=403, detail="Not the owner.")
    return user


class LoginBody(BaseModel):
    passcode: str = Field(min_length=1, max_length=256)


@router.post("/login")
@limiter.limit("5/minute", key_func=get_remote_address)
def login(request: Request, body: LoginBody):
    if not settings.owner_passcode:
        raise HTTPException(status_code=503, detail="Sign-in is not configured (OWNER_PASSCODE).")
    if not hmac.compare_digest(body.passcode.encode(), settings.owner_passcode.encode()):
        logger.warning("Failed sign-in attempt.")
        raise HTTPException(status_code=401, detail="Wrong passcode.")
    token, expires = issue_token()
    return {"token": token, "expires_at": expires.isoformat()}


@router.get("/me")
def me(user: UserContext = Depends(require_owner)):
    """Lets the web app check a stored token is still good."""
    return {"user": user.user_id}
