"""Advisory AI review endpoints.

The POST runs a model against the incident's evidence and stores the result; the
GET is scoped by project like every other incident read. Neither endpoint can
change the incident or act on a cluster.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ai, auth
from ..config import get_settings
from ..db import get_db
from ..models import AiReview, Incident

router = APIRouter(prefix="/incidents", tags=["ai"])


@router.post("/{incident_id}/ai-review")
def create_review(
    incident_id: str,
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    if not settings.ai_enabled or not settings.ai_url:
        raise HTTPException(status_code=503, detail="AI review is not configured")
    if db.get(Incident, incident_id) is None:
        raise HTTPException(status_code=404, detail="incident not found")
    try:
        return ai.review(incident_id, settings=settings, db=db)
    except Exception as exc:  # noqa: BLE001 - surface the model error, do not 500 the page
        raise HTTPException(status_code=502, detail=f"AI review failed: {exc}") from exc


@router.get("/{incident_id}/ai-review")
def get_review(
    incident_id: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="incident not found")
    auth.assert_project(db, actor, incident.project_id)
    row = db.scalar(
        select(AiReview)
        .where(AiReview.incident_id == incident_id)
        .order_by(AiReview.id.desc())
    )
    if row is None:
        raise HTTPException(status_code=404, detail="no AI review for this incident")
    return json.loads(row.output_json)
