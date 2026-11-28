"""Recent notifications for the signed-in viewer.

Built from incidents and their stage events, not a second event store, so a
notification cannot disagree with the incident timeline. Clients only see
projects they were invited to; admins see all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from .auth import Actor, visible_project_ids
from .db import SessionLocal
from .models import Incident, StageEvent


def collect(actor: Actor, *, limit: int = 20, db: Any = None) -> dict[str, Any]:
    own = db is None
    db = db or SessionLocal()
    try:
        allowed = visible_project_ids(db, actor)
        incidents = list(
            db.scalars(select(Incident).order_by(Incident.created_at.desc()).limit(200))
        )
        items: list[dict[str, Any]] = []
        for incident in incidents:
            if not actor.is_admin and incident.project_id not in allowed:
                continue
            when = incident.created_at.isoformat() if incident.created_at else ""
            items.append(
                {
                    "kind": "incident",
                    "title": incident.title,
                    "detail": f"{incident.trigger_source} · {incident.status}",
                    "at": when,
                    "project_id": incident.project_id,
                    "incident_id": incident.id,
                    "severity": incident.severity,
                }
            )
            stages = list(
                db.scalars(
                    select(StageEvent)
                    .where(StageEvent.incident_id == incident.id)
                    .where(StageEvent.name.in_(["remediate", "verify"]))
                    .where(StageEvent.status.in_(["done", "failed"]))
                    .order_by(StageEvent.id)
                )
            )
            for stage in stages:
                items.append(
                    {
                        "kind": stage.name,
                        "title": (
                            "Remediation applied"
                            if stage.name == "remediate" and stage.status == "done"
                            else "Verification failed"
                            if stage.name == "verify" and stage.status == "failed"
                            else f"{stage.name.capitalize()} {stage.status}"
                        ),
                        "detail": (stage.detail or "")[:200],
                        "at": (stage.finished_at or stage.started_at or incident.created_at).isoformat()
                        if (stage.finished_at or stage.started_at or incident.created_at)
                        else "",
                        "project_id": incident.project_id,
                        "incident_id": incident.id,
                        "severity": "ok" if stage.status == "done" else "bad",
                    }
                )
        items.sort(key=lambda item: item["at"], reverse=True)
        return {
            "source": "incidents",
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "notifications": items[:limit],
        }
    finally:
        if own:
            db.close()
