"""ChangeMedic control plane."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from prometheus_client import make_asgi_app

from .config import get_settings
from .db import init_db
from .routers import health, incidents, webhooks

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s",
)
log = logging.getLogger("changemedic")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_db()
    log.info(
        "startup mode=%s watched=%s/%s db=%s",
        settings.mode,
        settings.watched_namespace,
        settings.watched_service,
        settings.db_url,
    )
    yield
    log.info("shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="ChangeMedic",
        version=settings.version,
        description="Deployment-aware incident investigation and recovery",
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(webhooks.router)
    app.include_router(incidents.router)
    app.mount("/metrics", make_asgi_app())

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        """The incident list, the capsule and the report, in one page.

        Deliberately a single static file: no build step, no CDN, no framework,
        so the console keeps working in an air-gapped cluster (and on the day
        the incident is a broken frontend dependency).
        """
        return FileResponse(Path(__file__).parent / "static" / "index.html", media_type="text/html")

    @app.get("/api", include_in_schema=False)
    def root() -> dict:
        return {
            "service": "changemedic",
            "version": settings.version,
            "mode": settings.mode,
            "docs": "/docs",
            "endpoints": [
                "/healthz",
                "/incidents",
                "/incidents/{id}/report",
                "/incidents/{id}/capsule.tar.gz",
                "/webhooks/deploy",
                "/webhooks/alertmanager",
            ],
        }

    return app


app = create_app()
