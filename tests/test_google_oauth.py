import time
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from app.config import settings
from app.services import crypto, google_oauth


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(settings, "token_encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "google_oauth_client_id", "cid")
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "https://api.example/api/google/callback")


def test_encrypt_roundtrip():
    token = crypto.encrypt("refresh-123")
    assert token != "refresh-123"
    assert crypto.decrypt(token) == "refresh-123"


def test_state_roundtrip_and_tamper(monkeypatch):
    state = google_oauth.sign_state("u1")
    assert google_oauth.verify_state(state) == "u1"
    assert google_oauth.verify_state(state[:-2] + "xx") is None
    assert google_oauth.verify_state("garbage") is None
    real = time.time()
    monkeypatch.setattr(google_oauth.time, "time", lambda: real + 11 * 60)
    assert google_oauth.verify_state(state) is None


def test_auth_url_requests_offline_calendar_access():
    q = parse_qs(urlparse(google_oauth.build_auth_url("st")).query)
    assert q["access_type"] == ["offline"]
    assert q["prompt"] == ["consent"]
    assert q["state"] == ["st"]
    assert q["client_id"] == ["cid"]
    assert "https://www.googleapis.com/auth/calendar.events" in q["scope"][0]
