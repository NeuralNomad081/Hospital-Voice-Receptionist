"""
task_routes.py
POST /api/tasks/tick: send due reminders and the daily briefing.

Called every few minutes by an outside scheduler (see .github/workflows/tick.yml).
It needs the X-Cron-Secret header to match CRON_SECRET, and is refused when that is unset.
"""

import asyncio
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException

from app.config import settings
from app.db.database import get_db
from app.services import tasks

router = APIRouter(prefix="/api/tasks")


@router.post("/tick")
async def tick(x_cron_secret: str = Header(default=""), db=Depends(get_db)):
    if not settings.cron_secret or not hmac.compare_digest(x_cron_secret, settings.cron_secret):
        raise HTTPException(status_code=403, detail="Bad secret.")
    return await asyncio.to_thread(tasks.tick, db)
