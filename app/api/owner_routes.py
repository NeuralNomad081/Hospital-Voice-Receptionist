"""
owner_routes.py
Owner-only REST API for the web app: settings, contacts, call log, approvals, Google connect.
"""

import logging
from datetime import UTC, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.exc import IntegrityError

from app.api.auth import UserContext, require_owner
from app.config import settings
from app.db.database import get_db
from app.db.models import Call, Contact, PendingBooking, get_owner_settings
from app.services.booking import approve_pending, decline_pending
from app.services.calendar_service import CalendarUnavailable, get_owner_calendar
from app.services.callers import normalize_phone
from app.services.google_oauth import build_auth_url, exchange_code, sign_state, verify_state

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/owner", dependencies=[Depends(require_owner)])
google_router = APIRouter(prefix="/api/google")


# ---------------------------------------------------------------- settings


class SettingsBody(BaseModel):
    work_days: list[int] = Field(min_length=1)
    work_start: str
    work_end: str
    default_duration_min: int = Field(ge=15, le=240)
    buffer_min: int = Field(ge=0, le=60)
    max_per_day: int = Field(ge=1, le=20)
    briefing_time: str = Field(
        default="08:00", description='Local "HH:MM" for the daily briefing; "" turns it off'
    )

    @field_validator("work_days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("work_days must be 0 (Mon) to 6 (Sun)")
        return sorted(set(v))

    @field_validator("briefing_time")
    @classmethod
    def _briefing(cls, v: str) -> str:
        v = v.strip()
        if v:
            time.fromisoformat(v)  # raises ValueError for a bad time
        return v

    @model_validator(mode="after")
    def _hours(self):
        if time.fromisoformat(self.work_start) >= time.fromisoformat(self.work_end):
            raise ValueError("work_start must be before work_end")
        return self


def _settings_out(row) -> dict:
    return {
        "timezone": settings.owner_timezone,  # set by OWNER_TIMEZONE, not editable here
        "work_days": [int(d) for d in row.work_days.split(",") if d],
        "work_start": row.work_start,
        "work_end": row.work_end,
        "default_duration_min": row.default_duration_min,
        "buffer_min": row.buffer_min,
        "max_per_day": row.max_per_day,
        "briefing_time": row.briefing_time,
        "google_connected": bool(row.google_refresh_token_enc),
    }


@router.get("/settings")
def read_settings(db=Depends(get_db)):
    return _settings_out(get_owner_settings(db))


@router.put("/settings")
def write_settings(body: SettingsBody, db=Depends(get_db)):
    row = get_owner_settings(db)
    for key, value in body.model_dump().items():
        setattr(row, key, ",".join(map(str, value)) if key == "work_days" else value)
    db.commit()
    return _settings_out(row)


# ---------------------------------------------------------------- contacts


class ContactBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str
    email: str | None = None
    auto_book: bool = False
    notes: str | None = None


def _contact_out(c: Contact) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "phone_e164": c.phone_e164,
        "email": c.email,
        "auto_book": c.auto_book,
        "notes": c.notes,
    }


def _apply(c: Contact, body: ContactBody) -> None:
    phone = normalize_phone(body.phone)
    if phone is None:
        raise HTTPException(status_code=422, detail="That phone number isn't valid.")
    c.name, c.phone_e164, c.email, c.auto_book, c.notes = (
        body.name,
        phone,
        body.email or None,
        body.auto_book,
        body.notes,
    )


def _commit_or_conflict(db) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A contact with that number already exists.") from exc


@router.get("/contacts")
def list_contacts(db=Depends(get_db)):
    return [_contact_out(c) for c in db.query(Contact).order_by(Contact.name)]


@router.post("/contacts", status_code=201)
def create_contact(body: ContactBody, db=Depends(get_db)):
    c = Contact()
    _apply(c, body)
    db.add(c)
    _commit_or_conflict(db)
    return _contact_out(c)


def _get_contact(db, contact_id: int) -> Contact:
    c = db.get(Contact, contact_id)
    if c is None:
        raise HTTPException(status_code=404, detail="Contact not found.")
    return c


@router.put("/contacts/{contact_id}")
def update_contact(contact_id: int, body: ContactBody, db=Depends(get_db)):
    c = _get_contact(db, contact_id)
    _apply(c, body)
    _commit_or_conflict(db)
    return _contact_out(c)


@router.delete("/contacts/{contact_id}", status_code=204)
def delete_contact(contact_id: int, db=Depends(get_db)):
    db.delete(_get_contact(db, contact_id))
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- calls & approvals


@router.get("/calls")
def list_calls(limit: int = 50, db=Depends(get_db)):
    rows = db.query(Call).order_by(Call.started_at.desc()).limit(max(1, min(limit, 200)))
    return [
        {
            "id": c.id,
            "from_e164": c.from_e164,
            "role": c.role,
            "started_at": c.started_at,
            "ended_at": c.ended_at,
            "summary": c.summary,
            "outcome": c.outcome,
            "message": c.message,
            "callback_requested": c.callback_requested,
        }
        for c in rows
    ]


@router.get("/pending")
def list_pending(db=Depends(get_db)):
    rows = (
        db.query(PendingBooking).filter(PendingBooking.status == "pending").order_by(PendingBooking.start_at)
    )
    return [
        {
            "id": p.id,
            "caller_name": p.caller_name,
            "caller_e164": p.caller_e164,
            "caller_email": p.caller_email,
            "start_at": p.start_at,
            "end_at": p.end_at,
            "purpose": p.purpose,
            "created_at": p.created_at,
        }
        for p in rows
    ]


@router.post("/pending/{pending_id}/approve")
def approve(pending_id: int, db=Depends(get_db)):
    try:
        result = approve_pending(db, get_owner_calendar(db), pending_id, datetime.now(UTC))
    except CalendarUnavailable:
        result = "calendar_unavailable"
    return {"result": result}


@router.post("/pending/{pending_id}/decline")
def decline(pending_id: int, db=Depends(get_db)):
    return {"result": decline_pending(db, pending_id, datetime.now(UTC))}


# ---------------------------------------------------------------- Google connect


@google_router.get("/connect")
def google_connect(user: UserContext = Depends(require_owner)):
    return {"url": build_auth_url(sign_state(user.user_id))}


@google_router.get("/callback")
def google_callback(code: str, state: str, db=Depends(get_db)):
    user_id = verify_state(state)
    if not user_id or user_id != settings.owner_clerk_user_id:
        raise HTTPException(
            status_code=400, detail="Invalid or expired sign-in link. Start again from Settings."
        )
    exchange_code(db, code)
    return RedirectResponse(f"{settings.frontend_base_url}/settings?google=connected", status_code=302)
