"""Sessions, roles and per-project visibility.

Auth is opt-in for a trusted single-user install (``CM_AUTH_ENABLED=false``) and
on in the shipped chart. The same functions serve both modes: in the off mode
every request gets a synthetic admin actor, so no endpoint needs a second code
path and the whole API remains testable without a login.

Sessions are server-side: only a SHA-256 hash of the random token is stored, and
the browser receives an HttpOnly cookie. State-changing requests carrying that
cookie must echo a per-session CSRF token in ``X-CSRF-Token``; API clients using
a Bearer token are exempt because a stolen bearer token is not silently sent by
a browser.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, timedelta

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import AuditLog, Invite, LoginSession, Project, ProjectMember, User, utcnow

log = logging.getLogger("changemedic.auth")

SESSION_COOKIE = "cm_session"
CSRF_HEADER = "X-CSRF-Token"
_ITERATIONS = 200_000

_lock = threading.Lock()
_login_attempts: dict[str, tuple[int, float]] = {}


@dataclass(frozen=True)
class Actor:
    id: int | None
    email: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @classmethod
    def system(cls) -> Actor:
        return cls(id=None, email="local@changemedic", role="admin")


# -- passwords -----------------------------------------------------------------


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    salt_b64 = base64.b64encode(salt).decode()
    digest_b64 = base64.b64encode(digest).decode()
    return f"pbkdf2_sha256${_ITERATIONS}${salt_b64}${digest_b64}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, digest = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.b64decode(salt), int(iterations)
        )
        return hmac.compare_digest(candidate, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_expired(value) -> bool:
    """SQLite returns naive datetimes even for timezone-aware columns."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value < utcnow()


# -- sessions ------------------------------------------------------------------


def create_session(db: Session, user: User) -> tuple[str, str]:
    settings = get_settings()
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    db.add(
        LoginSession(
            token_hash=_hash_token(token),
            user_id=user.id,
            csrf_token=csrf,
            expires_at=utcnow() + timedelta(hours=settings.session_ttl_hours),
        )
    )
    db.add(user)
    db.commit()
    return token, csrf


def _session_for(request: Request, db: Session) -> LoginSession | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
    if not token:
        return None
    row = db.scalar(select(LoginSession).where(LoginSession.token_hash == _hash_token(token)))
    if row is not None and is_expired(row.expires_at):
        db.delete(row)
        db.commit()
        return None
    return row


def get_actor(request: Request, db: Session = Depends(get_db)) -> Actor:
    if not get_settings().auth_enabled:
        return Actor.system()
    session = _session_for(request, db)
    if session is None:
        raise HTTPException(status_code=401, detail="sign in to use this API")
    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="account is inactive")
    return Actor(id=user.id, email=user.email, role=user.role)


def require_admin(actor: Actor = Depends(get_actor)) -> Actor:
    if not actor.is_admin:
        raise HTTPException(status_code=403, detail="admin role required")
    return actor


def csrf_guard(request: Request, db: Session = Depends(get_db)) -> None:
    if not get_settings().auth_enabled:
        return
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.url.path.startswith("/webhooks/") or request.url.path.startswith("/auth/"):
        return
    if request.headers.get("authorization", "").lower().startswith("bearer "):
        return
    supplied = request.headers.get(CSRF_HEADER, "")
    session = _session_for(request, db)
    if not supplied or session is None or not hmac.compare_digest(supplied, session.csrf_token):
        raise HTTPException(status_code=403, detail=f"missing or wrong {CSRF_HEADER}")


# -- project scoping -----------------------------------------------------------


def visible_project_ids(db: Session, actor: Actor) -> set[str]:
    if actor.is_admin:
        return set(db.scalars(select(Project.id)).all())
    if actor.id is None:
        return set()
    return set(
        db.scalars(
            select(ProjectMember.project_id).where(ProjectMember.user_id == actor.id)
        ).all()
    )


def assert_project(db: Session, actor: Actor, slug: str) -> Project:
    from .projects import get_project  # local: avoids an import cycle at startup

    project = get_project(db, slug)
    # A client must not be able to distinguish "not mine" from "does not exist".
    if project is None or (not actor.is_admin and slug not in visible_project_ids(db, actor)):
        raise HTTPException(status_code=404, detail="project not found")
    return project


def audit(db: Session, actor: Actor, action: str, target: str = "", detail: str = "") -> None:
    db.add(
        AuditLog(
            actor=actor.email,
            action=action,
            target=target,
            detail=detail[:2000],
        )
    )
    db.commit()


# -- rate limiting -------------------------------------------------------------


def allow_attempt(key: str, limit: int = 5, window_seconds: int = 300) -> bool:
    """A small in-process limiter for login/signup; a shared store is better for HA."""
    now = time.monotonic()
    with _lock:
        count, started = _login_attempts.get(key, (0, now))
        if now - started > window_seconds:
            count, started = 0, now
        count += 1
        _login_attempts[key] = (count, started)
        return count <= limit


def clear_attempts(key: str) -> None:
    with _lock:
        _login_attempts.pop(key, None)


# -- bootstrap -----------------------------------------------------------------


def use_invite(db: Session, token: str, email: str) -> Invite | None:
    invite = db.scalar(select(Invite).where(Invite.token_hash == _hash_token(token)))
    if (
        invite is None
        or invite.used_at is not None
        or is_expired(invite.expires_at)
        or invite.email.strip().lower() != email.strip().lower()
    ):
        return None
    return invite


def seed_admin(db: Session) -> None:
    if not get_settings().auth_enabled:
        return
    settings = get_settings()
    existing = db.scalar(select(User).where(User.role == "admin"))
    if existing is not None:
        # Demo installs must not silently keep an old random bootstrap password
        # after the operator pins a known value in the chart.
        if settings.demo_login_enabled and settings.admin_password:
            existing.password_hash = hash_password(settings.admin_password)
            db.commit()
        return
    password = settings.admin_password
    if not password:
        password = secrets.token_urlsafe(18)
        log.warning("BOOTSTRAP ADMIN %s / %s (set CM_ADMIN_PASSWORD to control this)", settings.admin_email, password)
    admin = User(
        email=settings.admin_email.strip().lower(),
        password_hash=hash_password(password),
        role="admin",
    )
    db.add(admin)
    db.commit()
    log.info("seeded admin user %s", admin.email)
