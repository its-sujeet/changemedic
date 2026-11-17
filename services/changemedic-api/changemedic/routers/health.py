from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.version,
        "mode": settings.mode,
    }


@router.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@router.get("/monitor")
def monitor_status() -> dict:
    """The built-in watcher's settings, for the console and operators."""
    settings = get_settings()
    return {
        "enabled": settings.monitor_enabled,
        "interval_seconds": settings.monitor_interval_seconds,
        "error_rate_threshold": settings.monitor_error_rate,
        "min_requests": settings.monitor_min_requests,
        "dedupe_minutes": settings.monitor_dedupe_minutes,
    }
