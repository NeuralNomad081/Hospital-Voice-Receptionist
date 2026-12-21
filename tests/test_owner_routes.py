from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import owner_routes
from app.api.auth import UserContext, get_current_user
from app.config import settings
from app.db.database import get_db
from app.db.models import Call, Contact, get_owner_settings


@pytest.fixture
def make_client(db, monkeypatch):
    monkeypatch.setattr(settings, "owner_clerk_user_id", "owner")
    monkeypatch.setattr(settings, "token_encryption_key", Fernet.generate_key().decode())

    def _make(user_id="owner"):
        app = FastAPI()
        app.include_router(owner_routes.router)
        app.include_router(owner_routes.google_router)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: UserContext(user_id=user_id)
        return TestClient(app)

    return _make


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/owner/settings"),
        ("get", "/api/owner/contacts"),
        ("get", "/api/owner/calls"),
        ("get", "/api/owner/pending"),
        ("get", "/api/google/connect"),
    ],
)
def test_non_owner_forbidden(make_client, method, path):
    assert getattr(make_client("intruder"), method)(path).status_code == 403


def test_contact_create_normalises(make_client, db):
    r = make_client().post(
        "/api/owner/contacts", json={"name": "Riya", "phone": "98765 43210", "auto_book": True}
    )
    assert r.status_code == 201
    assert r.json()["phone_e164"] == "+919876543210"
    assert db.query(Contact).one().auto_book is True


def test_contact_bad_phone_and_duplicate(make_client):
    c = make_client()
    assert c.post("/api/owner/contacts", json={"name": "X", "phone": "abc"}).status_code == 422
    assert c.post("/api/owner/contacts", json={"name": "A", "phone": "9876543210"}).status_code == 201
    assert c.post("/api/owner/contacts", json={"name": "B", "phone": "+91 98765 43210"}).status_code == 409


def test_contact_update_and_delete(make_client):
    c = make_client()
    cid = c.post("/api/owner/contacts", json={"name": "A", "phone": "9876543210"}).json()["id"]
    assert c.put(
        f"/api/owner/contacts/{cid}", json={"name": "A2", "phone": "9876543210", "auto_book": True}
    ).json()["auto_book"]
    assert c.delete(f"/api/owner/contacts/{cid}").status_code == 204
    assert c.get("/api/owner/contacts").json() == []


def test_settings_roundtrip_and_validation(make_client, db):
    c = make_client()
    body = c.get("/api/owner/settings").json()
    assert body["work_days"] == [0, 1, 2, 3, 4] and body["google_connected"] is False
    body.update(work_start="09:00", max_per_day=3)
    assert c.put("/api/owner/settings", json=body).status_code == 200
    assert get_owner_settings(db).work_start == "09:00"
    assert (
        c.put("/api/owner/settings", json={**body, "work_start": "19:00", "work_end": "10:00"}).status_code
        == 422
    )
    assert c.put("/api/owner/settings", json={**body, "buffer_min": 90}).status_code == 422


def test_calls_newest_first(make_client, db):
    db.add_all(
        [
            Call(provider_call_id="a", started_at=datetime(2027, 1, 1, tzinfo=UTC)),
            Call(provider_call_id="b", started_at=datetime(2027, 1, 2, tzinfo=UTC), summary="hi"),
        ]
    )
    db.commit()
    rows = make_client().get("/api/owner/calls").json()
    assert [r["summary"] for r in rows] == ["hi", None]


def test_google_connect_returns_url(make_client):
    assert make_client().get("/api/google/connect").json()["url"].startswith("https://accounts.google.com/")


def test_google_callback_bad_state(make_client, db):
    with patch.object(owner_routes, "exchange_code") as ex:
        r = make_client().get(
            "/api/google/callback", params={"code": "c", "state": "bad"}, follow_redirects=False
        )
    assert r.status_code == 400
    ex.assert_not_called()


def test_google_callback_good_state_redirects(make_client, monkeypatch):
    monkeypatch.setattr(settings, "frontend_base_url", "https://app.example")
    state = owner_routes.sign_state("owner")
    with patch.object(owner_routes, "exchange_code") as ex:
        r = make_client().get(
            "/api/google/callback", params={"code": "c", "state": state}, follow_redirects=False
        )
    assert r.status_code == 302
    assert r.headers["location"] == "https://app.example/settings?google=connected"
    ex.assert_called_once()


def test_google_callback_state_for_other_user_rejected(make_client):
    state = owner_routes.sign_state("intruder")
    with patch.object(owner_routes, "exchange_code") as ex:
        r = make_client().get(
            "/api/google/callback", params={"code": "c", "state": state}, follow_redirects=False
        )
    assert r.status_code == 400
    ex.assert_not_called()
