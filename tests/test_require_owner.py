"""Passcode sign-in and session tokens."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import auth
from app.api.auth import OWNER_ID, UserContext, issue_token, require_owner
from app.api.limiter import limiter
from app.config import settings

PASSCODE = "correct horse battery staple"
SECRET = "s" * 40


@pytest.fixture(autouse=True)
def cfg(monkeypatch):
    monkeypatch.setattr(settings, "owner_passcode", PASSCODE)
    monkeypatch.setattr(settings, "session_secret", SECRET)
    limiter.reset()


@pytest.fixture
def client():
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(auth.router)

    @app.get("/private")
    def private(user: UserContext = Depends(require_owner)):
        return {"user": user.user_id}

    return TestClient(app)


def _login(client, passcode=PASSCODE):
    return client.post("/api/auth/login", json={"passcode": passcode})


def test_login_then_use_the_token(client):
    r = _login(client)
    assert r.status_code == 200
    token = r.json()["token"]
    assert client.get("/private", headers={"Authorization": f"Bearer {token}"}).json() == {"user": OWNER_ID}
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_wrong_passcode(client):
    assert _login(client, "nope").status_code == 401


def test_login_is_rate_limited(client):
    codes = [_login(client, "nope").status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_no_passcode_configured_means_no_sign_in(client, monkeypatch):
    monkeypatch.setattr(settings, "owner_passcode", "")
    assert _login(client, "").status_code in (422, 503)
    assert _login(client, "anything").status_code == 503


def test_missing_forged_and_expired_tokens_are_refused(client):
    assert client.get("/private").status_code == 401
    forged = jwt.encode(
        {
            "sub": OWNER_ID,
            "iss": auth.ISSUER,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(days=1),
        },
        "x" * 40,
        algorithm="HS256",
    )
    assert client.get("/private", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    old, _ = issue_token(datetime.now(UTC) - timedelta(days=settings.session_days + 1))
    r = client.get("/private", headers={"Authorization": f"Bearer {old}"})
    assert r.status_code == 401 and "expired" in r.json()["detail"]


def test_a_new_session_secret_signs_everyone_out(client, monkeypatch):
    token = _login(client).json()["token"]
    monkeypatch.setattr(settings, "session_secret", "t" * 40)
    assert client.get("/private", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_require_owner_rejects_other_subjects():
    with pytest.raises(HTTPException) as exc:
        require_owner(UserContext(user_id="someone_else"))
    assert exc.value.status_code == 403
