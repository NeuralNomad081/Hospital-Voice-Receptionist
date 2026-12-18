import pytest
from fastapi import HTTPException

from app.api.auth import UserContext, require_owner
from app.config import settings


def test_require_owner(monkeypatch):
    monkeypatch.setattr(settings, "owner_clerk_user_id", "user_owner")
    assert require_owner(UserContext(user_id="user_owner")).user_id == "user_owner"
    with pytest.raises(HTTPException) as exc:
        require_owner(UserContext(user_id="someone_else"))
    assert exc.value.status_code == 403


def test_require_owner_unset_rejects_everyone(monkeypatch):
    monkeypatch.setattr(settings, "owner_clerk_user_id", "")
    with pytest.raises(HTTPException):
        require_owner(UserContext(user_id=""))
