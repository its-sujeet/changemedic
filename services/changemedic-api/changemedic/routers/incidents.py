"""Incident API: list, inspect, timeline, and the (phase-gated) actions."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..config import get_settings
from ..db import get_db
from ..incidents import create_incident
from ..ledger import last_good_deployment, latest_deployment
from ..models import Incident, StageEvent
from ..pipeline import (
    capsule_json,
    investigate_incident,
    remediate_incident,
    reproduce_incident,
)
from ..projects import ProjectError, ensure_for_event
from ..report import render_markdown
from ..reproduce import reproduction_namespace
from ..schemas import DeploymentOut, IncidentCreate, IncidentDetail, IncidentOut, StageOut
from ..telemetry import INCIDENTS, REMEDIATIONS

router = APIRouter(
    prefix="/incidents",
    tags=["incidents"],
    dependencies=[Depends(auth.get_actor), Depends(auth.csrf_guard)],
)


def _get(db: Session, incident_id: str, actor: auth.Actor) -> Incident:
    incident = db.get(Incident, incident_id)
    if incident is None or (
        not actor.is_admin
        and incident.project_id not in auth.visible_project_ids(db, actor)
    ):
        raise HTTPException(status_code=404, detail="incident not found")
    return incident


@router.get("", response_model=list[IncidentOut])
def list_incidents(
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=500),
    status_filter: str | None = Query(default=None, alias="status"),
    project: str | None = Query(default=None, description="project slug"),
) -> list[Incident]:
    visible = auth.visible_project_ids(db, actor)
    if not visible:
        return []
    # Scope BEFORE limiting: otherwise a client with old incidents is shown an
    # empty list because the newest N rows all belong to other projects.
    stmt = select(Incident).where(Incident.project_id.in_(visible))
    if status_filter:
        stmt = stmt.where(Incident.status == status_filter)
    if project:
        stmt = stmt.where(Incident.project_id == project)
    stmt = stmt.order_by(Incident.created_at.desc()).limit(limit)
    return list(db.scalars(stmt).all())


@router.post("", response_model=IncidentOut, status_code=201)
def create(
    payload: IncidentCreate,
    background: BackgroundTasks,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> Incident:
    settings = get_settings()
    service = payload.service or settings.watched_service
    namespace = payload.namespace or settings.watched_namespace

    if payload.project.strip():
        project = auth.assert_project(db, actor, payload.project)
    else:
        try:
            project = ensure_for_event(db, service=service, namespace=namespace)
        except ProjectError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not actor.is_admin:
            raise HTTPException(
                status_code=422, detail="name a project you are a member of"
            )

    incident = create_incident(
        db,
        project_id=project.id,
        service=project.service,
        namespace=project.namespace,
        title=payload.title or "Manual investigation",
        severity=payload.severity,
        trigger_source=payload.trigger_source,
    )
    INCIDENTS.labels(incident.project_id, incident.severity, incident.trigger_source).inc()
    background.add_task(investigate_incident, incident.id)
    return incident


@router.get("/{incident_id}", response_model=IncidentDetail)
def detail(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> IncidentDetail:
    incident = _get(db, incident_id, actor)
    stages = list(
        db.scalars(
            select(StageEvent)
            .where(StageEvent.incident_id == incident.id)
            .order_by(StageEvent.stage)
        )
    )
    scope = incident.project_id or None
    current = latest_deployment(db, incident.service, incident.namespace, scope)
    last_good = last_good_deployment(
        db, incident.service, incident.namespace, scope, current=current
    )
    capsule = capsule_json(incident)

    base = IncidentOut.model_validate(incident)
    return IncidentDetail(
        **base.model_dump(),
        stages=[StageOut.model_validate(s) for s in stages],
        last_good=DeploymentOut.model_validate(last_good) if last_good else None,
        current=DeploymentOut.model_validate(current) if current else None,
        capsule=capsule,
    )


@router.get("/{incident_id}/timeline", response_model=list[StageOut])
def timeline(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> list[StageEvent]:
    incident = _get(db, incident_id, actor)
    return list(
        db.scalars(
            select(StageEvent)
            .where(StageEvent.incident_id == incident.id)
            .order_by(StageEvent.stage)
        )
    )


@router.get("/{incident_id}/capsule")
def capsule(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict:
    incident = _get(db, incident_id, actor)
    if not incident.capsule_path:
        raise HTTPException(status_code=404, detail="capsule not built yet")
    path = Path(incident.capsule_path) / "capsule.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="capsule file missing")
    return json.loads(path.read_text())


@router.post("/{incident_id}/remediate", status_code=202)
def remediate_now(
    incident_id: str,
    background: BackgroundTasks,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict:
    """Plan from policy and act if the policy allows it without a human."""
    incident = _get(db, incident_id, actor)
    if not incident.fault_class:
        raise HTTPException(status_code=409, detail="incident has no fault class yet")
    REMEDIATIONS.labels(incident.project_id, "policy", "queued").inc()
    background.add_task(remediate_incident, incident.id)
    return {"incident_id": incident.id, "status": "remediation_queued"}


@router.post("/{incident_id}/apply", status_code=202)
def apply_proposal(
    incident_id: str,
    background: BackgroundTasks,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict:
    """A human approved the proposal recorded by stage 7."""
    incident = _get(db, incident_id, actor)
    if incident.status not in ("awaiting_approval", "verification_failed", "reproduced"):
        raise HTTPException(
            status_code=409,
            detail=f"nothing to approve in status '{incident.status}'",
        )
    REMEDIATIONS.labels(incident.project_id, "approved", "queued").inc()
    background.add_task(remediate_incident, incident.id, approved=True)
    return {"incident_id": incident.id, "status": "remediation_queued", "approved": True}


@router.get("/{incident_id}/report")
def report(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> PlainTextResponse:
    """The capsule as Markdown — the same view CI and the UI show."""
    incident = _get(db, incident_id, actor)
    if not incident.capsule_path:
        raise HTTPException(status_code=404, detail="capsule not built yet")
    stages = list(
        db.scalars(
            select(StageEvent)
            .where(StageEvent.incident_id == incident.id)
            .order_by(StageEvent.stage)
        )
    )
    text = render_markdown(
        Path(incident.capsule_path),
        stages=[
            {"stage": s.stage, "name": s.name, "status": s.status, "detail": s.detail}
            for s in stages
        ],
        incident={"status": incident.status, "fault_class": incident.fault_class},
    )
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


@router.get("/{incident_id}/capsule.tar.gz")
def capsule_archive(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> Response:
    """The capsule as one file a reviewer can check offline.

    ``manifest.sha256`` travels inside the archive, so the recipient verifies the
    evidence with ``sha256sum -c`` and does not have to trust this service. Entry
    names are relative to the incident id and the archive is written from the
    files on disk only — nothing is recomputed at download time.
    """
    incident = _get(db, incident_id, actor)
    if not incident.capsule_path:
        raise HTTPException(status_code=404, detail="capsule not built yet")
    root = Path(incident.capsule_path)
    if not root.is_dir():
        raise HTTPException(status_code=410, detail="capsule directory is gone")

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=f"{incident_id}/{path.relative_to(root)}")
    return Response(
        buffer.getvalue(),
        media_type="application/gzip",
        headers={
            "content-disposition": f'attachment; filename="{incident_id}.tar.gz"',
        },
    )


@router.post("/{incident_id}/investigate", status_code=202)
def investigate_again(
    incident_id: str,
    background: BackgroundTasks,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict:
    incident = _get(db, incident_id, actor)
    background.add_task(investigate_incident, incident.id)
    return {"incident_id": incident.id, "status": "investigation_queued"}


@router.post("/{incident_id}/reproduce", status_code=202)
def reproduce(
    incident_id: str,
    background: BackgroundTasks,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict:
    incident = _get(db, incident_id, actor)
    if not incident.fault_class:
        raise HTTPException(
            status_code=409,
            detail="incident has no fault class yet; run the investigation first",
        )
    background.add_task(reproduce_incident, incident.id)
    return {
        "incident_id": incident.id,
        "status": "reproduction_queued",
        "namespace": reproduction_namespace(incident.id),
    }
