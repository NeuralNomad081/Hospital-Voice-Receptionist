"""
auth.py
Clerk JWT verification.

Hardening notes
---------------
- Signature is verified against Clerk's JWKS (RS256).
- `exp` is always enforced (PyJWT default).
- `iss` (issuer) is enforced against the Clerk frontend-API host derived
  from the publishable key — a token signed by your Clerk instance but
  with a different `iss` (e.g. another Clerk project sharing the key
  prefix) is rejected.
- `aud` is enforced ONLY if `CLERK_JWT_AUDIENCE` is set in env.
  Clerk's default session token does not include `aud`; you must enable
  a JWT template that adds it for this check to be meaningful.
- JWKS client is cached for the process lifetime to avoid refetching JWKS
  on every request (PyJWKClient caches keys internally).
"""

import base64
import logging
from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)
security = HTTPBearer()


@lru_cache(maxsize=1)
def _clerk_host() -> str:
    """
    Decode the Clerk frontend-API host from the publishable key.
    Format: pk_<env>_<base64(host + '$')>
    """
    publishable_key = settings.next_public_clerk_publishable_key
    if not publishable_key:
        raise HTTPException(status_code=500, detail="Clerk not configured")

    try:
        pub_key_base64 = publishable_key.split("_")[-1]
        pub_key_base64 += "=" * ((4 - len(pub_key_base64) % 4) % 4)
        decoded = base64.b64decode(pub_key_base64).decode("utf-8")
        host = decoded.strip("$").strip("/")
        if not host or "." not in host:
            raise ValueError(f"Decoded host looks invalid: {host!r}")
        return host
    except Exception as exc:
        logger.error("Failed to decode Clerk publishable key: %s", exc)
        raise HTTPException(status_code=500, detail="Invalid Clerk config") from exc


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    return PyJWKClient(f"https://{_clerk_host()}/.well-known/jwks.json", cache_keys=True)


def _expected_issuer() -> str:
    return f"https://{_clerk_host()}"


class UserContext(BaseModel):
    user_id: str


def get_current_user(credentials: HTTPAuthorizationCredentials = Security(security)) -> UserContext:
    token = credentials.credentials

    decode_options = {
        "verify_signature": True,
        "verify_exp": True,
        "verify_nbf": True,
        "verify_iat": True,
        "verify_iss": True,
        "require": ["exp", "iat", "iss", "sub"],
    }
    audience = settings.clerk_jwt_audience or None
    if audience:
        decode_options["verify_aud"] = True
        decode_options["require"].append("aud")
    else:
        decode_options["verify_aud"] = False

    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(token)
        data = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=_expected_issuer(),
            audience=audience,
            options=decode_options,
            leeway=10,  # tolerate small clock skew
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired") from None
    except jwt.InvalidIssuerError:
        logger.warning("JWT issuer mismatch")
        raise HTTPException(status_code=401, detail="Invalid token issuer") from None
    except jwt.InvalidAudienceError:
        logger.warning("JWT audience mismatch")
        raise HTTPException(status_code=401, detail="Invalid token audience") from None
    except jwt.MissingRequiredClaimError as exc:
        logger.warning("JWT missing required claim: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid token") from exc
    except jwt.DecodeError as exc:
        logger.warning("JWT decode error: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid token") from exc
    except jwt.PyJWKClientError as exc:
        logger.error("JWK Client Error: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid token signing key") from exc
    except Exception as exc:
        logger.exception("Unexpected auth error: %s", exc)
        raise HTTPException(status_code=401, detail="Could not validate credentials") from exc

    sub = data.get("sub")
    if not sub or not isinstance(sub, str):
        raise HTTPException(status_code=401, detail="Token missing subject")

    return UserContext(user_id=sub)


def require_owner(user: UserContext = Depends(get_current_user)) -> UserContext:
    """Single-owner app: only the configured Clerk user may use owner endpoints."""
    if not settings.owner_clerk_user_id or user.user_id != settings.owner_clerk_user_id:
        raise HTTPException(status_code=403, detail="Not the owner.")
    return user
