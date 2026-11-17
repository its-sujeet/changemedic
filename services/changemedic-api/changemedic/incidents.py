"""Incident lifecycle helpers: ids, stage bookkeeping, deduplication."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Incident, StageEvent, utcnow
from .telemetry import STAGE_NAMES as METRIC_STAGE_NAMES
from .telemetry import STAGES as STAGE_METRIC

STAGES: list[tuple[int, str]] = [
    (1, "trigger"),
    (2, "collect"),
    (3, "correlate"),
    (4, "hypothesize"),
    (5, "capsule"),
    (6, "reproduce"),
    (7, "remediate"),
    (8, "verify"),
]

STAGE_NAMES = dict(STAGES)


def new_incident_id() -> str:
    now = datetime.now(UTC)
    return f"inc-{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def create_incident(
    db: Session,
    *,
    service: str,
    namespace: str,
    title: str,
    project_id: str = "",
    severity: str = "warning",
    trigger_source: str = "manual",
    alert_name: str = "",
    alert_fingerprint: str = "",
) -> Incident:
    incident = Incident(
        id=new_incident_id(),
        project_id=project_id,
        service=service,
        namespace=namespace,
        title=title,
        severity=severity,
        trigger_source=trigger_source,
        alert_name=alert_name,
        alert_fingerprint=alert_fingerprint,
        status="open",
    )
    db.add(incident)
    for stage, name in STAGES:
        db.add(StageEvent(incident_id=incident.id, stage=stage, name=name, status="pending"))
    db.flush()

    trigger = db.scalars(
        select(StageEvent).where(
            StageEvent.incident_id == incident.id, StageEvent.stage == 1
        )
    ).first()
    if trigger is not None:
        trigger.status = "done"
        trigger.detail = f"triggered by {trigger_source}"
        trigger.started_at = utcnow()
        trigger.finished_at = utcnow()

    db.commit()
    db.refresh(incident)
    return incident


def set_stage(
    db: Session, incident: Incident, stage: int, status: str, detail: str = ""
) -> None:
    row = db.scalars(
        select(StageEvent).where(
            StageEvent.incident_id == incident.id, StageEvent.stage == stage
        )
    ).first()
    if row is None:
        return
    row.status = status
    if detail:
        row.detail = detail
    if status == "running" and row.started_at is None:
        row.started_at = utcnow()
    if status in ("done", "failed", "skipped"):
        row.finished_at = utcnow()
        if row.started_at is None:
            row.started_at = row.finished_at
    db.add(row)
    db.commit()
    if status in ("done", "failed", "skipped") and row.started_at and row.finished_at:
        started = row.started_at
        finished = row.finished_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        if finished.tzinfo is None:
            finished = finished.replace(tzinfo=UTC)
        seconds = (finished - started).total_seconds()
        STAGE_METRIC.labels(METRIC_STAGE_NAMES.get(stage, str(stage))).observe(max(0, seconds))


def find_recent_by_fingerprint(db: Session, fingerprint: str, minutes: int = 15) -> Incident | None:
    if not fingerprint:
        return None
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    stmt = (
        select(Incident)
        .where(
            Incident.alert_fingerprint == fingerprint,
            Incident.created_at >= cutoff,
            Incident.status.notin_(("resolved", "failed")),
        )
        .order_by(Incident.created_at.desc())
        .limit(1)
    )
    return db.scalars(stmt).first()
