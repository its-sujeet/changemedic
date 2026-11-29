"""ChangeMedic control plane."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from prometheus_client import make_asgi_app

from . import logwatch, monitor, telemetry
from .config import get_settings
from .db import SessionLocal, init_db
from .projects import ensure_default_project
from .routers import (
    ai,
    ai_agent,
    auth,
    dashboards,
    demo,
    health,
    incidents,
    integrations,
    projects,
    webhooks,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s",
)
log = logging.getLogger("changemedic")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_db()
    # The workload this install was configured for exists as a project before
    # the first event arrives, so the console opens with something selected and
    # a single-project install keeps the demo's probe.
    db = SessionLocal()
    try:
        default = ensure_default_project(db)
        log.info(
            "startup mode=%s watched=%s/%s project=%s db=%s",
            settings.mode,
            default.namespace,
            default.service,
            default.id,
            settings.db_url,
        )
    finally:
        db.close()
    watcher = asyncio.create_task(monitor.monitor_loop()) if settings.monitor_enabled else None
    logwatcher = asyncio.create_task(logwatch.logwatch_loop()) if settings.logwatch_enabled else None
    yield
    if watcher is not None:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher
    if logwatcher is not None:
        logwatcher.cancel()
        with suppress(asyncio.CancelledError):
            await logwatcher
    log.info("shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="ChangeMedic",
        version=settings.version,
        description="Deployment-aware incident investigation and recovery",
        lifespan=lifespan,
    )
    @app.middleware("http")
    async def observe_requests(request, call_next):
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            path = getattr(route, "path", None) or "unmatched"
            telemetry.HTTP_REQUESTS.labels(request.method, path, str(status_code)).inc()
            telemetry.HTTP_LATENCY.labels(request.method, path).observe(
                time.perf_counter() - started
            )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(ai.router)
    app.include_router(ai_agent.router)
    app.include_router(demo.router)
    app.include_router(webhooks.router)
    app.include_router(projects.router)
    app.include_router(integrations.router)
    app.include_router(incidents.router)
    app.include_router(dashboards.router)
    app.mount("/metrics", make_asgi_app())

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        """The incident list, the capsule and the report, in one page.

        Deliberately a single static file: no build step, no CDN, no framework,
        so the console keeps working in an air-gapped cluster (and on the day
        the incident is a broken frontend dependency).
        """
        return FileResponse(Path(__file__).parent / "static" / "index.html", media_type="text/html")

    @app.get("/client", include_in_schema=False)
    def client_portal() -> FileResponse:
        """A minimal developer-facing page: only the viewer's own project."""
        return FileResponse(Path(__file__).parent / "static" / "client.html", media_type="text/html")

    @app.get("/api", include_in_schema=False)
    def root() -> dict:
        return {
            "service": "changemedic",
            "version": settings.version,
            "mode": settings.mode,
            "auth_enabled": settings.auth_enabled,
            "grafana_url": settings.grafana_url,
            "monitor_enabled": settings.monitor_enabled,
            "monitor_interval_seconds": settings.monitor_interval_seconds,
            "demo_controls_enabled": settings.demo_controls_enabled,
            "demo_login": (
                {
                    "admin_email": settings.admin_email,
                    "admin_password": settings.admin_password,
                    "client_email": settings.demo_client_email,
                    "client_password": settings.demo_client_password,
                }
                if settings.demo_login_enabled
                else None
            ),
            "docs": "/docs",
            "endpoints": [
                "/healthz",
                "/projects",
                "/incidents",
                "/incidents/{id}/report",
                "/incidents/{id}/capsule.tar.gz",
                "/webhooks/deploy",
                "/webhooks/alertmanager",
            ],
        }

    return app


app = create_app()
