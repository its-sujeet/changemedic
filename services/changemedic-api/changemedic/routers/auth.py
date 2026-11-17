"""Login, invite-only signup and admin management of users.

The console is a separate static file, so these endpoints are its only view of
identity. A successful login sets an HttpOnly cookie and returns a CSRF token;
the console echoes that token on every mutating request. Webhooks never use this
surface — they are authenticated by signature and stay reachable without a
session.
"""

from __future__ import annotations

import json
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..config import get_settings
from ..db import get_db
from ..models import Invite, ProjectMember, User, utcnow
from ..schemas import InviteIn, InviteOut, LoginIn, MeOut, SignupIn, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


def _user_out(db: Session, user: User) -> UserOut:
    projects = [] if user.role == "admin" else list(
        db.scalars(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)).all()
    )
    return UserOut(
        id=user.id,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        projects=projects,
    )


def _set_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=settings.external_url.startswith("https://"),
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )


def _me(db: Session, request: Request) -> MeOut:
    settings = get_settings()
    if not settings.auth_enabled:
        return MeOut(
            authenticated=True,
            auth_enabled=False,
            user=UserOut(id=0, email="local@changemedic", role="admin", is_active=True),
            csrf_token=None,
        )
    session = auth._session_for(request, db)
    if session is None:
        return MeOut(authenticated=False, auth_enabled=True)
    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        return MeOut(authenticated=False, auth_enabled=True)
    return MeOut(
        authenticated=True,
        auth_enabled=True,
        user=_user_out(db, user),
        csrf_token=session.csrf_token,
    )


@router.get("/me", response_model=MeOut)
def me(request: Request, db: Session = Depends(get_db)) -> MeOut:
    return _me(db, request)


@router.post("/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)) -> MeOut:
    settings = get_settings()
    if not settings.auth_enabled:
        return _me(db, request)
    email = body.email.strip().lower()
    key = f"login:{request.client.host if request.client else 'unknown'}:{email}"
    if not auth.allow_attempt(key):
        raise HTTPException(status_code=429, detail="too many sign-in attempts; try again later")
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not user.is_active or not auth.verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="wrong email or password")
    auth.clear_attempts(key)
    token, csrf = auth.create_session(db, user)
    user.last_login_at = utcnow()
    db.add(user)
    db.commit()
    auth.audit(db, auth.Actor(user.id, user.email, user.role), "login", user.email)
    # Build the response from the fresh session; _me would read the old cookie.
    response = JSONResponse(
        MeOut(
            authenticated=True,
            auth_enabled=True,
            user=_user_out(db, user),
            csrf_token=csrf,
        ).model_dump()
    )
    _set_cookie(response, token)
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: Session = Depends(get_db)) -> Response:
    settings = get_settings()
    if settings.auth_enabled:
        session = auth._session_for(request, db)
        if session is not None:
            actor = auth.get_actor(request, db)
            auth.audit(db, actor, "logout", actor.email)
            db.delete(session)
            db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@router.post("/signup")
def signup(body: SignupIn, request: Request, db: Session = Depends(get_db)) -> MeOut:
    settings = get_settings()
    if not settings.auth_enabled:
        return _me(db, request)
    email = body.email.strip().lower()
    key = f"signup:{request.client.host if request.client else 'unknown'}"
    if not auth.allow_attempt(key):
        raise HTTPException(status_code=429, detail="too many signup attempts; try again later")
    invite = auth.use_invite(db, body.token, email)
    if invite is None:
        raise HTTPException(status_code=400, detail="invite is invalid, expired, or for another email")
    if len(body.password) < 8:
        raise HTTPException(status_code=422, detail="password must be at least 8 characters")
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise HTTPException(status_code=409, detail="an account with that email already exists")
    user = User(email=email, password_hash=auth.hash_password(body.password), role=invite.role)
    db.add(user)
    db.flush()
    invited_projects = json.loads(invite.project_ids or "[]")
    for slug in invited_projects:
        db.add(ProjectMember(user_id=user.id, project_id=slug))
    invite.used_at = utcnow()
    db.add(invite)
    db.commit()
    auth.clear_attempts(key)
    auth.audit(db, auth.Actor(user.id, user.email, user.role), "signup", email)
    token, csrf = auth.create_session(db, user)
    response = JSONResponse(
        MeOut(
            authenticated=True,
            auth_enabled=True,
            user=_user_out(db, user),
            csrf_token=csrf,
        ).model_dump()
    )
    _set_cookie(response, token)
    return response


@router.get("/users", response_model=list[UserOut])
def users(
    _admin: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> list[UserOut]:
    return [_user_out(db, user) for user in db.scalars(select(User).order_by(User.email))]


@router.get("/invites", response_model=list[InviteOut])
def invites(
    _admin: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> list[InviteOut]:
    base = get_settings().external_url.rstrip("/")
    return [
        InviteOut(
            token=row.token_hash,
            email=row.email,
            role=row.role,
            project_ids=json.loads(row.project_ids or "[]"),
            expires_at=row.expires_at.isoformat(timespec="seconds"),
            url=base + "/#/signup?token=" + row.token_hash,
        )
        for row in db.scalars(select(Invite).order_by(Invite.created_at.desc()))
        if row.used_at is None
    ]


@router.post("/invites", response_model=InviteOut, status_code=201)
def create_invite(
    body: InviteIn,
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> InviteOut:
    settings = get_settings()
    if body.role not in ("admin", "client"):
        raise HTTPException(status_code=422, detail="role must be admin or client")
    token = secrets.token_urlsafe(24)
    row = Invite(
        token_hash=auth._hash_token(token),
        email=body.email.strip().lower(),
        role=body.role,
        project_ids=json.dumps(body.project_ids),
        created_by=actor.id,
        expires_at=utcnow() + timedelta(hours=max(1, min(body.ttl_hours, 720))),
    )
    db.add(row)
    db.commit()
    auth.audit(db, actor, "invite.created", row.email, ",".join(body.project_ids))
    return InviteOut(
        token=token,
        email=row.email,
        role=row.role,
        project_ids=body.project_ids,
        expires_at=row.expires_at.isoformat(timespec="seconds"),
        url=settings.external_url.rstrip("/") + "/#/signup?token=" + token,
    )


@router.patch("/users/{user_id}/active", response_model=UserOut)
def set_active(
    user_id: int,
    active: bool,
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> UserOut:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    user.is_active = active
    db.add(user)
    db.commit()
    auth.audit(db, actor, "user.active" if active else "user.disabled", user.email)
    return _user_out(db, user)


@router.post("/users/{user_id}/projects", response_model=UserOut)
def set_projects(
    user_id: int,
    project_ids: list[str],
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> UserOut:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    db.query(ProjectMember).where(ProjectMember.user_id == user_id).delete()
    for slug in project_ids:
        db.add(ProjectMember(user_id=user_id, project_id=slug))
    db.commit()
    auth.audit(db, actor, "user.projects", user.email, ",".join(project_ids))
    return _user_out(db, user)
