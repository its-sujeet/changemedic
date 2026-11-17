"""Inbound event surface: CI/CD deployments and Alertmanager alerts.

Both webhooks resolve a *project* before they write anything. That resolution is
what makes multi-project work without a second configuration surface:

  * a deploy/alert may name a project explicitly (``project`` slug or label),
  * otherwise the ``(service, namespace)`` pair is matched against the registry,
  * otherwise the project is registered on the spot.

The last rule is the onboarding story: point CI at ChangeMedic for a service
nobody has declared, and the first deploy creates its project, its ledger scope
and its namespace-scoped policy. Nothing is silently attached to the bootstrap
project — that would put one team's incident in another team's ledger.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..incidents import create_incident, find_recent_by_fingerprint
from ..ledger import record_deployment
from ..pipeline import investigate_incident
from ..projects import ProjectError, ensure_for_event, get_project
from ..schemas import AlertmanagerPayload, DeployEvent, DeploymentOut

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
log = logging.getLogger("changemedic.webhooks")


@router.post("/deploy", response_model=DeploymentOut, status_code=status.HTTP_201_CREATED)
def deploy(event: DeployEvent, db: Session = Depends(get_db)) -> DeploymentOut:
    if event.project.strip():
        project = get_project(db, event.project)
        if project is None:
            raise HTTPException(
                status_code=404, detail=f"project '{event.project}' is not registered"
            )
    else:
        try:
            project = ensure_for_event(
                db,
                service=event.service,
                namespace=event.namespace,
                environment=event.environment,
            )
        except ProjectError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    deployment = record_deployment(db, event, project_id=project.id)
    log.info(
        "deploy project=%s service=%s ns=%s image=%s rev=%s commit=%s",
        project.id,
        deployment.service,
        deployment.namespace,
        f"{deployment.image_repo}:{deployment.image_tag}",
        deployment.helm_revision,
        deployment.commit_sha[:8],
    )
    return DeploymentOut.model_validate(deployment)


@router.post("/alertmanager")
def alertmanager(
    payload: AlertmanagerPayload,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    created: list[str] = []
    deduped: list[str] = []

    for alert in payload.alerts:
        if alert.status != "firing":
            continue
        fingerprint = alert.fingerprint or alert.labels.get("alertname", "")
        existing = find_recent_by_fingerprint(db, fingerprint)
        if existing is not None:
            deduped.append(existing.id)
            continue

        service = alert.labels.get("service", settings.watched_service)
        namespace = alert.labels.get("namespace", settings.watched_namespace)
        slug = alert.labels.get("project", "")
        if slug.strip():
            project = get_project(db, slug)
            if project is None:
                raise HTTPException(
                    status_code=404, detail=f"project '{slug}' is not registered"
                )
        else:
            project = ensure_for_event(
                db, service=service, namespace=namespace
            )

        alert_name = alert.labels.get("alertname", "Alert")
        summary = alert.annotations.get("summary") or alert.annotations.get("description") or ""
        incident = create_incident(
            db,
            project_id=project.id,
            service=project.service,
            namespace=project.namespace,
            title=summary or alert_name,
            severity=alert.labels.get("severity", "warning"),
            trigger_source="alertmanager",
            alert_name=alert_name,
            alert_fingerprint=fingerprint,
        )
        created.append(incident.id)
        background.add_task(investigate_incident, incident.id)
        log.info(
            "incident %s created from alert %s (project %s)",
            incident.id,
            alert_name,
            project.id,
        )

    return {"created": created, "deduped": deduped, "firing": len(payload.alerts)}
