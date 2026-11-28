"""Database-backed leases for work that must run in only one replica.

The API can run with more than one replica once the job lock is no longer an
in-process ``threading.Lock``. A lease is a row in ``worker_leases`` with an
expiry, taken atomically with ``INSERT ... ON CONFLICT ... DO UPDATE ... WHERE
expired``. That statement works on both SQLite (tests, single node) and
Postgres (production), so the same code path is exercised everywhere.

Leases are short and renewable. A replica that dies leaves the row behind; the
next tick takes it once the TTL passes. Nothing here is a general queue: it is
a mutual-exclusion primitive for the three singleton jobs in the service
(monitor, log watcher, and one-at-a-time reproduction/remediation).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from .db import SessionLocal


def new_holder() -> str:
    return f"{uuid.uuid4().hex}"


def acquire(name: str, holder: str, *, ttl_seconds: int = 120, db: Any = None) -> bool:
    """Take the lease if it is free or expired. Never blocks."""
    own = db is None
    db = db or SessionLocal()
    try:
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=ttl_seconds)
        result = db.execute(
            text(
                "INSERT INTO worker_leases (name, holder, expires_at) "
                "VALUES (:name, :holder, :expires) "
                "ON CONFLICT (name) DO UPDATE SET "
                "holder = excluded.holder, expires_at = excluded.expires_at "
                "WHERE worker_leases.expires_at <= :now"
            ),
            {
                "name": name,
                "holder": holder,
                "expires": expires.replace(tzinfo=None),
                "now": now.replace(tzinfo=None),
            },
        )
        db.commit()
        return (result.rowcount or 0) > 0
    finally:
        if own:
            db.close()


def renew(name: str, holder: str, *, ttl_seconds: int = 120, db: Any = None) -> bool:
    """Extend a lease we still hold. False means another replica owns it now."""
    own = db is None
    db = db or SessionLocal()
    try:
        expires = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
        result = db.execute(
            text(
                "UPDATE worker_leases SET expires_at = :expires "
                "WHERE name = :name AND holder = :holder"
            ),
            {"name": name, "holder": holder, "expires": expires.replace(tzinfo=None)},
        )
        db.commit()
        return (result.rowcount or 0) > 0
    finally:
        if own:
            db.close()


def release(name: str, holder: str, *, db: Any = None) -> None:
    own = db is None
    db = db or SessionLocal()
    try:
        db.execute(
            text("DELETE FROM worker_leases WHERE name = :name AND holder = :holder"),
            {"name": name, "holder": holder},
        )
        db.commit()
    finally:
        if own:
            db.close()
