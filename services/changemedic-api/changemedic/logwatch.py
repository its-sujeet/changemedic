"""Log-signal detection from Loki.

Prometheus rules and the built-in probe watcher catch failed requests. This
watcher catches what metrics do not say: a panic, a traceback or a burst of 500s
in the container logs. It is optional (`CM_LOGWATCH_ENABLED`), and it uses the
same incident path as every other detector — dedupe by fingerprint, create the
incident, queue the pipeline — so the ledger/correlation/verification behaviour
is identical.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
from sqlalchemy import select

from .config import Settings
from .db import SessionLocal
from .incidents import create_incident, find_recent_by_fingerprint
from .models import Project
from .telemetry import INCIDENTS, WEBHOOKS

log = logging.getLogger("changemedic.logwatch")

# Each pattern is (name, severity, LogQL line filter). The selector's namespace
# comes from the project row, never from a request parameter.
PATTERNS = (
    ("panic", "critical", '|= "panic"'),
    ("traceback", "warning", '|= "Traceback"'),
    ("server_error", "warning", '|~ "status.?=?500|[ \\t]500[ \\t]"'),
)

LogGetter = Any  # callable(path, params) -> Loki JSON; injected in tests


def _http_get(url: str, timeout: float) -> LogGetter:
    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        response = httpx.get(url.rstrip("/") + path, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()

    return get


def expression(namespace: str, window: str, filter_: str) -> str:
    """`sum(count_over_time({namespace="demo"} |= "panic" [2m]))`."""
    return f'sum(count_over_time({{namespace="{namespace}"}} {filter_} [{window}]))'


def _count(payload: dict[str, Any]) -> int:
    results = (payload.get("data") or {}).get("result") or []
    total = 0.0
    for item in results:
        try:
            total += float(item.get("value", [0, 0])[1])
        except (TypeError, ValueError, IndexError):
            continue
    return int(total)


def check_project(
    project_id: str,
    settings: Settings,
    *,
    get: LogGetter | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Probe one project's logs. Returns the created incident as a dict, if any."""
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is None or not project.enabled:
            return {}
        namespace = project.namespace.strip()
        if not namespace.replace("-", "").replace("_", "").isalnum():
            log.warning("logwatch refused unsafe namespace for %s", project_id)
            return {}

        getter = get or _http_get(settings.loki_url, timeout=4.0)
        stamp = time.time() if now is None else now
        created: dict[str, Any] = {}
        for name, severity, filter_ in PATTERNS:
            fingerprint = f"logwatch:{project.id}:{name}"
            if find_recent_by_fingerprint(db, fingerprint, settings.logwatch_dedupe_minutes):
                continue
            try:
                payload = getter(
                    "/loki/api/v1/query",
                    {
                        "query": expression(namespace, settings.logwatch_window, filter_),
                        "time": f"{stamp:.0f}",
                    },
                )
                hits = _count(payload)
            except Exception as exc:  # noqa: BLE001 - Loki can be down; that is a result
                log.warning("logwatch query failed for %s/%s: %s", project_id, name, exc)
                continue
            if hits < settings.logwatch_min_events:
                continue
            incident = create_incident(
                db,
                project_id=project.id,
                service=project.service,
                namespace=project.namespace,
                title=f"{name} burst in {project.service} logs ({hits} in {settings.logwatch_window})",
                severity=severity,
                trigger_source="logwatch",
                alert_name=name,
                alert_fingerprint=fingerprint,
            )
            INCIDENTS.labels(project.id, severity, "logwatch").inc()
            WEBHOOKS.labels("logwatch", "created").inc()
            log.warning("logwatch opened %s for %s (%s: %s)", incident.id, project_id, name, hits)
            created = {"id": incident.id, "project_id": project.id, "pattern": name, "hits": hits}
        return created


async def logwatch_loop() -> None:
    settings = get_settings_safe()
    log.info(
        "log watcher started: every %ss, >= %s events in %s from %s",
        settings.logwatch_interval_seconds,
        settings.logwatch_min_events,
        settings.logwatch_window,
        settings.loki_url,
    )
    investigating: set[asyncio.Task] = set()
    from . import worker_lease

    holder = worker_lease.new_holder()
    lease = worker_lease
    owns = False
    try:
        while True:
            await asyncio.sleep(settings.logwatch_interval_seconds)
            owns = (
                lease.renew("logwatch", holder, ttl_seconds=120)
                if owns
                else lease.acquire("logwatch", holder, ttl_seconds=120)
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
                        found = await asyncio.to_thread(check_project, project_id, settings)
                    except Exception:  # noqa: BLE001 - one project must not stop the loop
                        log.exception("logwatch failed for %s", project_id)
                        continue
                    if found:
                        from .pipeline import investigate_incident

                        task = asyncio.create_task(
                            asyncio.to_thread(investigate_incident, found["id"])
                        )
                        investigating.add(task)
                        task.add_done_callback(investigating.discard)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep watching after a transient fault
                log.exception("logwatch tick failed")
    finally:
        if owns:
            lease.release("logwatch", holder)


def get_settings_safe() -> Settings:
    from .config import get_settings

    return get_settings()
