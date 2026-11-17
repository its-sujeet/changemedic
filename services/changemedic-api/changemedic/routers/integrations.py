"""Developer-facing onboarding: GitHub, the installable agent, and a live pulse.

Everything here is per project (`/projects/{slug}/…`) because a developer
onboards one service, not an installation. Three surfaces:

  * `/github` — the repository connection (write-only token, HMAC secret,
    optional workflow to dispatch on push) and its smoke test;
  * `/agent` — the manifest the developer applies to *their* deployment so
    alerts arrive with the labels this project is keyed on;
  * `/pulse` — one bounded probe now, so the project page can show a live number
    instead of "run an investigation to see whether it is up".
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import agent, auth, crypto, github
from ..db import get_db
from ..metrics import probe_reading
from ..models import Deployment, GitHubConnection, Incident, Project, utcnow
from ..projects import probe_for
from ..schemas import GitHubIn
from ..telemetry import PULSES


def _linked_events(db: Session, project_id: str, commit) -> dict[str, Any]:
    """What this push led to: a release in the ledger, and nearby incidents.

    A commit is not a deploy, so this is a *link*, not a promotion: the ledger
    still owns which revision was healthy. Incidents in the window are shown as
    related evidence, not asserted to be caused by the commit.
    """
    short = commit.sha[:7]
    deployments = db.scalars(
        select(Deployment)
        .where(
            Deployment.project_id == project_id,
            or_(Deployment.commit_sha == commit.sha, Deployment.commit_sha.startswith(short)),
        )
        .order_by(Deployment.deployed_at.desc())
        .limit(5)
    ).all()
    start = commit.received_at - timedelta(minutes=30)
    end = commit.received_at + timedelta(hours=2)
    incidents = db.scalars(
        select(Incident)
        .where(
            Incident.project_id == project_id,
            Incident.created_at >= start,
            Incident.created_at <= end,
        )
        .order_by(Incident.created_at.desc())
        .limit(5)
    ).all()
    return {
        "deployments": [
            {
                "revision": d.helm_revision,
                "status": d.status,
                "deployed_at": d.deployed_at.isoformat(timespec="seconds") if d.deployed_at else None,
                "image": (d.image_repo + ":" + d.image_tag) if d.image_repo else "",
            }
            for d in deployments
        ],
        "incidents": [
            {
                "id": i.id,
                "title": i.title,
                "status": i.status,
                "created_at": i.created_at.isoformat(timespec="seconds") if i.created_at else None,
            }
            for i in incidents
        ],
    }


router = APIRouter(
    prefix="/projects",
    tags=["integrations"],
    dependencies=[Depends(auth.get_actor), Depends(auth.csrf_guard)],
)

# One probe against a live service can take a few seconds; a page that polls
# must not queue a request per tick.
_PULSE_TTL_SECONDS = 5.0
_pulse_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _project(db: Session, slug: str, actor: auth.Actor) -> Project:
    return auth.assert_project(db, actor, slug)


def _commit_with_links(db: Session, project_id: str, commit) -> dict[str, Any]:
    return github.commit_out(commit) | _linked_events(db, project_id, commit)


@router.get("/{slug}/github")
def get_github(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = _project(db, slug, actor)
    conn = github.connection(db, project.id)
    if conn is None:
        return {"connected": False, "project_id": project.id, "repo": "", "branch": ""}
    payload = github.out(conn)
    payload["connected"] = True
    payload["commits"] = [_commit_with_links(db, project.id, c) for c in github.commits(db, project.id, limit=5)]
    return payload


@router.put("/{slug}/github")
def put_github(
    slug: str,
    body: GitHubIn,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = _project(db, slug, actor)
    try:
        repo = github.normalise_repo(body.repo)
        branch = github.normalise_branch(body.branch)
        workflow = github.normalise_workflow(body.workflow)
    except github.GitHubError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    conn = github.connection(db, project.id)
    if conn is None:
        conn = GitHubConnection(project_id=project.id)
        db.add(conn)
    conn.repo = repo
    conn.branch = branch
    conn.workflow = workflow
    conn.dispatch = body.dispatch
    # `None` keeps the stored value, `""` clears it: the console never receives
    # the token, so it cannot send one back, and "unchanged" must not mean
    # "deleted".
    if body.token is not None:
        conn.token = crypto.encrypt(body.token.strip())
    if body.secret is not None:
        conn.secret = crypto.encrypt(body.secret.strip())
    conn.check_detail = ""
    conn.checked_at = None
    db.add(conn)
    db.commit()
    db.refresh(conn)
    payload = github.out(conn)
    payload["connected"] = True
    payload["commits"] = [_commit_with_links(db, project.id, c) for c in github.commits(db, project.id, limit=5)]
    return payload


@router.delete("/{slug}/github", status_code=status.HTTP_204_NO_CONTENT)
def delete_github(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> Response:
    project = _project(db, slug, actor)
    conn = github.connection(db, project.id)
    if conn is not None:
        db.delete(conn)
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{slug}/github/test")
def test_github(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = _project(db, slug, actor)
    conn = github.connection(db, project.id)
    if conn is None or not conn.repo:
        raise HTTPException(status_code=404, detail="no repository connected for this project")
    ok, detail = github.check(conn)
    conn.checked_at = utcnow()
    conn.check_detail = detail
    db.add(conn)
    db.commit()
    return {"ok": ok, "detail": detail, "repo": conn.repo, "branch": conn.branch}


@router.get("/{slug}/commits")
def list_commits(
    slug: str,
    limit: int = 20,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    project = _project(db, slug, actor)
    return [
        _commit_with_links(db, project.id, c)
        for c in github.commits(db, project.id, limit=max(1, min(limit, 100)))
    ]


@router.get("/{slug}/agent")
def get_agent(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = _project(db, slug, actor)
    return agent.manifest(project, probe_for(project))


@router.get("/{slug}/pulse")
def get_pulse(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = _project(db, slug, actor)
    probe = probe_for(project)

    cached = _pulse_cache.get(project.id)
    if cached is not None and time.time() - cached[0] < _PULSE_TTL_SECONDS:
        return cached[1]

    if probe is None:
        payload = {
            "available": False,
            "detail": "no probe configured: set one to measure traffic from here",
            "reading": None,
            "at": utcnow().isoformat(timespec="seconds"),
        }
        _pulse_cache[project.id] = (time.time(), payload)
        return payload

    try:
        reading = probe_reading(
            project.namespace,
            project.service,
            probe=probe,
            kubeconfig=project.kubeconfig,
        )
    except Exception as exc:  # noqa: BLE001 - a failed measurement is a result
        payload = {
            "available": False,
            "detail": f"{type(exc).__name__}: {exc}",
            "reading": None,
            "at": utcnow().isoformat(timespec="seconds"),
        }
        _pulse_cache[project.id] = (time.time(), payload)
        return payload

    payload = {
        "available": reading.get("source") == "probe",
        "detail": reading.get("detail", ""),
        "reading": reading,
        "at": utcnow().isoformat(timespec="seconds"),
    }
    PULSES.labels(project.id, "available" if payload["available"] else "unavailable").inc()
    _pulse_cache[project.id] = (time.time(), payload)
    return payload
