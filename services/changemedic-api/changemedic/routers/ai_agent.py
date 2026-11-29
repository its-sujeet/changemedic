"""Developer-owned AI agent endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ai_agent, auth
from ..config import get_settings
from ..db import get_db
from ..models import AiAction, Incident

router = APIRouter(tags=["ai-agent"])


@router.get("/projects/{slug}/ai-policy")
def read_policy(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = auth.assert_project(db, actor, slug)
    return ai_agent.get_policy(db, project.id)


@router.patch("/projects/{slug}/ai-policy")
def write_policy(
    slug: str,
    body: dict[str, Any],
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    project = auth.assert_project(db, actor, slug)
    try:
        result = ai_agent.set_policy(
            db,
            project.id,
            actor.email,
            enabled=body.get("enabled"),
            autonomy=body.get("autonomy"),
            allowed_actions=body.get("allowed_actions"),
            allowed_namespaces=body.get("allowed_namespaces"),
            max_risk=body.get("max_risk"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    auth.audit(db, actor, "ai-policy", project.id, str(result))
    return result


@router.post("/incidents/{incident_id}/ai-agent/run")
def run_agent(
    incident_id: str,
    background: BackgroundTasks,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")
    auth.assert_project(db, actor, incident.project_id)
    if not get_settings().ai_enabled or not get_settings().ai_url:
        raise HTTPException(status_code=503, detail="AI is not configured")
    try:
        result = ai_agent.decide(incident_id, settings=get_settings(), db=db)
    except Exception as exc:  # noqa: BLE001 - surface model errors, keep the API stable
        raise HTTPException(status_code=502, detail=f"agent failed: {exc}") from exc
    if result["status"] == "queued":
        background.add_task(ai_agent.execute, result["id"])
    return result


@router.get("/ai-agent/actions")
def list_actions(
    limit: int = 20,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Recent AI decisions across projects the viewer may see."""
    allowed = auth.visible_project_ids(db, actor)
    if not allowed:
        return {"actions": []}
    rows = db.scalars(
        select(AiAction)
        .where(AiAction.project_id.in_(allowed))
        .order_by(AiAction.id.desc())
        .limit(limit)
    ).all()
    return {
        "actions": [
            {
                "id": row.id,
                "incident_id": row.incident_id,
                "project_id": row.project_id,
                "action": row.action,
                "status": row.status,
                "decision": __import__("json").loads(row.decision or "{}"),
                "reason": row.reason,
                "model": row.model,
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
            for row in rows
        ]
    }


@router.get("/incidents/{incident_id}/ai-log")
def read_log(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")
    auth.assert_project(db, actor, incident.project_id)
    rows = db.scalars(
        select(AiAction).where(AiAction.incident_id == incident_id).order_by(AiAction.id)
    ).all()
    return {
        "incident_id": incident_id,
        "actions": [
            {
                "id": row.id,
                "action": row.action,
                "status": row.status,
                "decision": __import__("json").loads(row.decision or "{}"),
                "reason": row.reason,
                "model": row.model,
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
            for row in rows
        ],
    }
