import base64
import logging
from fastapi import HTTPException, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import jwt
from jwt import PyJWKClient
from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)
security = HTTPBearer()

def get_jwks_url() -> str:
    publishable_key = settings.next_public_clerk_publishable_key
    if not publishable_key:
        logger.error("Missing NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY")
        raise HTTPException(status_code=500, detail="Clerk not configured")

    try:
        # Split on underscore, taking the last part
        parts = publishable_key.split('_')
        pub_key_base64 = parts[-1]
        
        # Add padding if needed
        pub_key_base64 += "=" * ((4 - len(pub_key_base64) % 4) % 4)
        
        decoded = base64.b64decode(pub_key_base64).decode('utf-8')
        # The decoded string usually ends with '$'
        domain = decoded.strip('$')
        return f"https://{domain}/.well-known/jwks.json"
    except Exception as e:
        logger.error(f"Error decoding clerk publishable key: {e}")
        raise HTTPException(status_code=500, detail="Invalid Clerk config")

class UserContext(BaseModel):
    user_id: str

def get_current_user(credentials: HTTPAuthorizationCredentials = Security(security)) -> UserContext:
    token = credentials.credentials
    jwks_url = get_jwks_url()
    
    try:
        jwks_client = PyJWKClient(jwks_url)
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        
        data = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            options={"verify_aud": False}
        )
        return UserContext(user_id=data.get("sub"))
    except jwt.PyJWKClientError as e:
        logger.error(f"JWK Client Error: {e}")
        raise HTTPException(status_code=401, detail="Invalid token signing key")
    except jwt.DecodeError as e:
        logger.error(f"Token decode error: {e}")
        raise HTTPException(status_code=401, detail="Invalid token")
    except jwt.ExpiredSignatureError:
        logger.error("Token expired")
        raise HTTPException(status_code=401, detail="Token expired")
    except Exception as e:
        logger.error(f"Auth error: {e}")
        raise HTTPException(status_code=401, detail="Could not validate credentials")
