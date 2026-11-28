"""Built-in active monitoring: no Prometheus or alert rules required.

ChangeMedic already knows the probe for every project and already has the code
that replays it. This module runs that probe on a timer for every enabled
project and opens an incident when the failure rate stays high. A developer
therefore gets real-time detection from the moment a project is registered —
no monitoring stack to install, no webhook to point at the console, no rule to
write. The Prometheus/Grafana layer stays optional for teams that already have
it.

Incidents are deduplicated by a per-project fingerprint for a configurable
window, so one ongoing outage produces one incident, not one every 15 seconds.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from . import worker_lease
from .config import get_settings
from .db import SessionLocal
from .incidents import create_incident, find_recent_by_fingerprint
from .metrics import probe_reading
from .models import Project
from .projects import probe_for
from .telemetry import INCIDENTS, MONITOR_CHECKS

log = logging.getLogger("changemedic.monitor")


def failing(reading: dict[str, Any] | None, settings=None) -> bool:
    """Pure decision, so the threshold can be tested without a cluster."""
    settings = settings or get_settings()
    if not reading or reading.get("source") != "probe":
        return False
    requests = reading.get("requests") or 0
    errors = reading.get("errors") or 0
    if requests < settings.monitor_min_requests:
        return False
    return (errors / requests) >= settings.monitor_error_rate


def check_project(project_id: str) -> str | None:
    """Probe one project and open an incident if it is failing. Returns its id."""
    settings = get_settings()
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is None or not project.enabled:
            return None
        spec = probe_for(project)
        if spec is None:
            return None
        try:
            reading = probe_reading(
                project.namespace,
                project.service,
                probe=spec,
                kubeconfig=project.kubeconfig,
            )
        except Exception as exc:  # noqa: BLE001 - a failed measurement is a result
            log.warning("monitor probe failed for %s: %s", project_id, exc)
            return None

        result = "failing" if failing(reading, settings) else "healthy"
        MONITOR_CHECKS.labels(project_id, result).inc()
        if result == "healthy":
            return None

        fingerprint = "monitor:" + project.id
        if find_recent_by_fingerprint(db, fingerprint, settings.monitor_dedupe_minutes):
            return None
        incident = create_incident(
            db,
            project_id=project.id,
            service=project.service,
            namespace=project.namespace,
            title=project.service + " is failing its automated health probe",
            severity="critical",
            trigger_source="monitor",
            alert_name="HighErrorRate",
            alert_fingerprint=fingerprint,
        )
        INCIDENTS.labels(project.id, "critical", "monitor").inc()
        log.warning("auto-monitor opened %s for %s", incident.id, project.id)
        return incident.id


async def monitor_loop() -> None:
    settings = get_settings()
    log.info(
        "auto-monitor started: every %ss, error rate >= %.0f%% over %s requests",
        settings.monitor_interval_seconds,
        settings.monitor_error_rate * 100,
        settings.monitor_min_requests,
    )
    investigating: set[asyncio.Task] = set()
    holder = worker_lease.new_holder()
    owns = False
    try:
        while True:
            await asyncio.sleep(settings.monitor_interval_seconds)
            # Only one replica probes; otherwise each replica would open its own
            # incident for the same sustained outage.
            owns = (
                worker_lease.renew("monitor", holder, ttl_seconds=120)
                if owns
                else worker_lease.acquire("monitor", holder, ttl_seconds=120)
            )
            if not owns:
                continue
            try:
                with SessionLocal() as db:
                    project_ids = list(
                        db.scalars(select(Project.id).where(Project.enabled.is_(True)))
                    )
                for project_id in project_ids:
                    try:
                        incident_id = await asyncio.to_thread(check_project, project_id)
                        if incident_id:
                            from .pipeline import investigate_incident

                            task = asyncio.create_task(
                                asyncio.to_thread(investigate_incident, incident_id)
                            )
                            investigating.add(task)
                            task.add_done_callback(investigating.discard)
                    except Exception:  # noqa: BLE001 - one project must not stop the loop
                        log.exception("auto-monitor failed for %s", project_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep watching after a transient fault
                log.exception("auto-monitor tick failed")
    finally:
        if owns:
            worker_lease.release("monitor", holder)
