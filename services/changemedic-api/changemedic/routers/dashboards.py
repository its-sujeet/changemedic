"""Role-scoped dashboard data for the console.

Two endpoints, two audiences:

  ``GET /dashboards/projects/{slug}``  a client's own project — the workload's
                                       metrics plus that project's incidents,
                                       deploys, pulses and remediations
  ``GET /dashboards/control-plane``    ChangeMedic itself — admin only

The scope is decided here, not by the caller: the project's namespace, service
and id come from the database row the actor is allowed to see. There is no
`?namespace=` to edit, so a developer cannot widen their own view by changing
the URL.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import alerts as alert_module
from .. import auth, baseline, dashboards, logs, notifications, protect
from ..config import get_settings
from ..db import get_db
from ..models import Project

router = APIRouter(prefix="/dashboards", tags=["dashboards"])


@router.get("/projects/{slug}/logs")
def project_logs(
    slug: str,
    limit: int = Query(30, ge=1, le=200),
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Recent Loki lines for the workload, scoped by project membership."""
    project = auth.assert_project(db, actor, slug)
    return logs.recent(project.namespace, project.service, get_settings(), limit=limit)


@router.get("/alerts")
def active_alerts(
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Prometheus alerts for the projects this actor may see."""
    return alert_module.collect(actor, get_settings(), db=db)


@router.get("/notifications")
def recent_notifications(
    limit: int = Query(20, ge=1, le=100),
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Incident and remediation events scoped to the viewer's projects."""
    return notifications.collect(actor, limit=limit, db=db)


@router.get("/baselines")
def baselines(
    actor: auth.Actor = Depends(auth.require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deviation observations for every project. Never opens an incident."""
    projects = db.scalars(select(Project)).all()
    settings = get_settings()
    return {
        "projects": [
            baseline.observe(p.id, p.namespace, p.service, settings) for p in projects
        ]
    }


@router.get("/protect")
def protect_posture(
    actor: auth.Actor = Depends(auth.require_admin),
) -> dict[str, Any]:
    """Signed-upatch state and unsigned-load attempts. Read-only."""
    return protect.posture(get_settings())


@router.get("/control-plane")
def control_plane(
    window: str = Query(dashboards.RANGE_WINDOW),
    step: str = Query(dashboards.RANGE_STEP),
    actor: auth.Actor = Depends(auth.require_admin),
) -> dict[str, Any]:
    """ChangeMedic's own numbers. The admin dashboard, without Grafana."""
    return dashboards.collect(
        dashboards.control_plane_panels(),
        settings=get_settings(),
        window=window,
        step=step,
    )


@router.get("/projects/{slug}")
def project_dashboard(
    slug: str,
    window: str = Query(dashboards.RANGE_WINDOW),
    step: str = Query(dashboards.RANGE_STEP),
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """One project's dashboard for a member of that project (admins: any)."""
    project = auth.assert_project(db, actor, slug)
    try:
        panels = dashboards.project_panels(
            namespace=project.namespace,
            service=project.service,
            project=project.id,
        )
    except ValueError as exc:  # a stored name PromQL cannot be built from
        return {
            "source": "prometheus",
            "available": False,
            "detail": str(exc),
            "window": window,
            "step": step,
            "collected_at": "",
            "panels": [],
        }
    return dashboards.collect(panels, settings=get_settings(), window=window, step=step)
