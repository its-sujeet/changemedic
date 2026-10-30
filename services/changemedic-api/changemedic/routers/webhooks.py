"""Inbound event surface: CI/CD deployments and Alertmanager alerts."""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, status
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..incidents import create_incident, find_recent_by_fingerprint
from ..ledger import record_deployment
from ..pipeline import investigate_incident
from ..schemas import AlertmanagerPayload, DeployEvent, DeploymentOut

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
log = logging.getLogger("changemedic.webhooks")


@router.post("/deploy", response_model=DeploymentOut, status_code=status.HTTP_201_CREATED)
def deploy(event: DeployEvent, db: Session = Depends(get_db)) -> DeploymentOut:
    deployment = record_deployment(db, event)
    log.info(
        "deploy service=%s ns=%s image=%s rev=%s commit=%s",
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

        alert_name = alert.labels.get("alertname", "Alert")
        summary = alert.annotations.get("summary") or alert.annotations.get("description") or ""
        incident = create_incident(
            db,
            service=alert.labels.get("service", settings.watched_service),
            namespace=alert.labels.get("namespace", settings.watched_namespace),
            title=summary or alert_name,
            severity=alert.labels.get("severity", "warning"),
            trigger_source="alertmanager",
            alert_name=alert_name,
            alert_fingerprint=fingerprint,
        )
        created.append(incident.id)
        background.add_task(investigate_incident, incident.id)
        log.info("incident %s created from alert %s", incident.id, alert_name)

    return {"created": created, "deduped": deduped, "firing": len(payload.alerts)}
