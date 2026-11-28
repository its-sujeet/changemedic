"""Active alerts, scoped to the projects the viewer may see.

The source is Prometheus's `/api/v1/alerts`, the same alert set Alertmanager
routes to ChangeMedic. A client is matched by the alert's `project` label or by
its `service`/`namespace` pair against the projects they were invited to; an
admin sees everything. No request parameter can widen the scope.
"""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select

from .auth import Actor, visible_project_ids
from .config import Settings
from .db import SessionLocal
from .models import Project

Getter = Any


def _http_get(url: str, timeout: float) -> Getter:
    def get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        response = httpx.get(url.rstrip("/") + path, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()

    return get


def collect(
    actor: Actor,
    settings: Settings,
    *,
    get: Getter | None = None,
    db: Any = None,
) -> dict[str, Any]:
    own = db is None
    db = db or SessionLocal()
    try:
        allowed = visible_project_ids(db, actor)
        rows = {
            (p.namespace, p.service): p.id
            for p in db.scalars(select(Project)).all()
        }
    finally:
        if own:
            db.close()

    base: dict[str, Any] = {
        "source": "prometheus",
        "alerts": [],
        "counts": {"firing": 0, "pending": 0},
    }
    if not settings.prometheus_url:
        return {**base, "available": False, "detail": "Prometheus is not configured"}
    getter = get or _http_get(settings.prometheus_url, 4.0)
    try:
        payload = getter("/api/v1/alerts")
    except Exception as exc:  # noqa: BLE001 - an outage is a result, not a 500
        return {**base, "available": False, "detail": f"{type(exc).__name__}: {exc}"}

    items: list[dict[str, Any]] = []
    for item in (payload.get("data") or {}).get("alerts") or []:
        labels = item.get("labels") or {}
        project = str(labels.get("project") or "")
        if project not in allowed:
            matched = rows.get((str(labels.get("namespace") or ""), str(labels.get("service") or "")))
            project = matched if matched and matched in allowed else ""
        if not actor.is_admin and project not in allowed:
            continue
        state = str(item.get("state") or "pending")
        if state in base["counts"]:
            base["counts"][state] += 1
        annotations = item.get("annotations") or {}
        items.append(
            {
                "name": str(labels.get("alertname") or "Alert"),
                "state": state,
                "severity": str(labels.get("severity") or "warning"),
                "service": str(labels.get("service") or ""),
                "namespace": str(labels.get("namespace") or ""),
                "project_id": project,
                "summary": str(annotations.get("summary") or annotations.get("description") or ""),
                "started_at": item.get("startsAt") or "",
                "fingerprint": str(item.get("fingerprint") or labels.get("alertname") or ""),
            }
        )
    items.sort(key=lambda a: (a["state"] != "firing", a["name"]))
    return {**base, "available": True, "detail": "", "alerts": items}
