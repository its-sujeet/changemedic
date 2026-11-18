"""Admin-only demo controls: create triggers and events from the console.

These endpoints exist so a demo or a developer evaluation can break a service,
fire an alert, record a push and report a deploy with a click instead of four
terminals. They are disabled by default and gated on the admin role; every call
is written to the audit log. They do not replace the real webhooks — they build
the same payloads and call the same internal functions.
"""

from __future__ import annotations

import secrets
from typing import Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import auth, github
from ..config import get_settings
from ..db import get_db
from ..incidents import create_incident
from ..ledger import record_deployment
from ..models import Project
from ..pipeline import investigate_incident
from ..schemas import DeployEvent
from ..telemetry import DEPLOYMENTS, INCIDENTS

router = APIRouter(
    prefix="/demo",
    tags=["demo"],
    dependencies=[Depends(auth.get_actor), Depends(auth.csrf_guard)],
)


def _enabled() -> None:
    if not get_settings().demo_controls_enabled:
        raise HTTPException(status_code=404, detail="demo controls are not enabled")


def _project(db: Session, slug: str, actor: auth.Actor) -> Project:
    return auth.assert_project(db, actor, slug)


@router.post("/{slug}/alert")
def demo_alert(
    slug: str,
    background: BackgroundTasks,
    body: dict[str, Any] = Body(default_factory=dict),
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict:
    _enabled()
    project = _project(db, slug, actor)
    name = str(body.get("alert_name") or "HighErrorRate")
    severity = str(body.get("severity") or "critical")
    summary = str(body.get("summary") or project.service + " is failing (demo trigger)")
    fingerprint = "demo:" + secrets.token_hex(6)
    incident = create_incident(
        db,
        project_id=project.id,
        service=project.service,
        namespace=project.namespace,
        title=summary,
        severity=severity,
        trigger_source="demo",
        alert_name=name,
        alert_fingerprint=fingerprint,
    )
    auth.audit(db, actor, "demo.alert", project.id, name)
    INCIDENTS.labels(project.id, severity, "demo").inc()
    background.add_task(investigate_incident, incident.id)
    return {"incident_id": incident.id, "trigger_source": "demo"}


@router.post("/{slug}/push")
def demo_push(
    slug: str,
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict:
    _enabled()
    project = _project(db, slug, actor)
    conn = github.connection(db, project.id)
    repo = conn.repo if conn and conn.repo else "acme/" + project.service
    sha = secrets.token_hex(20)
    payload = {
        "ref": "refs/heads/" + (conn.branch if conn else "main"),
        "repository": {"full_name": repo},
        "head_commit": {
            "id": sha,
            "message": "demo: synthetic push from the ChangeMedic console",
            "author": {"name": "demo-dev"},
            "url": "https://github.com/" + repo + "/commit/" + sha,
        },
    }
    commit = github.record_push(db, project.id, payload)
    auth.audit(db, actor, "demo.push", project.id, sha[:7])
    if commit is None:
        raise HTTPException(status_code=400, detail="push payload carried no commit")
    return {"sha": commit.sha, "short": commit.sha[:7], "repo": repo}


@router.post("/{slug}/deploy")
def demo_deploy(
    slug: str,
    body: dict[str, Any] = Body(default_factory=dict),
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict:
    _enabled()
    project = _project(db, slug, actor)
    event = DeployEvent(
        project=project.id,
        service=project.service,
        namespace=project.namespace,
        environment=project.environment,
        image=str(body.get("image") or "demo/checkout:latest"),
        commit_sha=str(body.get("commit_sha") or ""),
        helm_revision=body.get("helm_revision"),
        deployed_by="demo-console",
        status=str(body.get("status") or "deployed"),
    )
    deployment = record_deployment(db, event, project_id=project.id)
    DEPLOYMENTS.labels(project.id, deployment.status).inc()
    auth.audit(db, actor, "demo.deploy", project.id, str(deployment.helm_revision))
    return {"id": deployment.id, "revision": deployment.helm_revision, "status": deployment.status}


def _control_app(project: Project, body: dict[str, Any]) -> dict:
    url = f"http://{project.service}.{project.namespace}.svc.cluster.local/control"
    try:
        response = httpx.post(url, json=body, timeout=5.0)
        response.raise_for_status()
        return response.json()
    except Exception as exc:  # noqa: BLE001 - the app's answer is reported, not hidden
        raise HTTPException(status_code=502, detail=f"demo app control failed: {exc}") from exc


@router.post("/{slug}/break")
def demo_break(
    slug: str,
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict:
    _enabled()
    project = _project(db, slug, actor)
    result = _control_app(project, {"fail_rate": 1, "latency_ms": 0, "ready": "true"})
    auth.audit(db, actor, "demo.break", project.id)
    return {"ok": True, "app": result, "note": "pods stay Ready; traffic now fails"}


@router.post("/{slug}/heal")
def demo_heal(
    slug: str,
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict:
    _enabled()
    project = _project(db, slug, actor)
    result = _control_app(project, {"fail_rate": 0, "latency_ms": 0, "ready": "true"})
    auth.audit(db, actor, "demo.heal", project.id)
    return {"ok": True, "app": result}
