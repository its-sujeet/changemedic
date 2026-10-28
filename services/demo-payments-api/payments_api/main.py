"""payments-api — the demo workload ChangeMedic investigates.

Endpoints are deliberately boring so that faults come from Kubernetes
(images, commands, limits, probes) rather than from the application pretending
to be broken.

Configuration (all from the environment, so Helm values drive everything):

  DB_URL      required by /readyz; a missing value is a real readiness fault
  FEE_BPS     fee in basis points (default 250 = 2.50%)
  MAX_TOTAL   guard rail; totals above this return HTTP 500
  APP_VERSION reported by /healthz and every /charge response
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from .fee import compute_total

LOG_FORMAT = "%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s"
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format=LOG_FORMAT)
log = logging.getLogger("payments-api")

APP_VERSION = os.getenv("APP_VERSION", "1.0.0")
FEE_BPS = int(os.getenv("FEE_BPS", "250"))
MAX_TOTAL = float(os.getenv("MAX_TOTAL", "10000"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info(
        "startup version=%s fee_bps=%s max_total=%s db_configured=%s",
        APP_VERSION,
        FEE_BPS,
        MAX_TOTAL,
        bool(os.getenv("DB_URL")),
    )
    yield
    log.info("shutdown version=%s", APP_VERSION)


app = FastAPI(title="payments-api", version=APP_VERSION, lifespan=lifespan)
STARTED_AT = time.time()


@app.middleware("http")
async def access_log(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    log.info(
        "request method=%s path=%s status=%s duration_ms=%.1f",
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - t0) * 1000,
    )
    return response


@app.get("/healthz")
def healthz() -> dict:
    """Liveness: the process can serve requests."""
    return {"status": "ok", "version": APP_VERSION, "uptime_s": round(time.time() - STARTED_AT, 1)}


@app.get("/readyz")
def readyz() -> dict:
    """Readiness: required configuration is present."""
    if not os.getenv("DB_URL"):
        raise HTTPException(status_code=503, detail="DB_URL is not configured")
    return {"status": "ready", "version": APP_VERSION}


class ChargeRequest(BaseModel):
    amount: float = Field(gt=0, description="Principal amount")
    currency: str = Field(default="USD", min_length=3, max_length=3)


@app.post("/charge")
def charge(req: ChargeRequest) -> dict:
    total = compute_total(req.amount, FEE_BPS)
    if total > MAX_TOTAL:
        log.error(
            "charge_rejected amount=%s total=%s max_total=%s version=%s",
            req.amount,
            total,
            MAX_TOTAL,
            APP_VERSION,
        )
        raise HTTPException(status_code=500, detail="total exceeds configured limit")
    return {
        "amount": req.amount,
        "fee": round(total - req.amount, 2),
        "total": total,
        "currency": req.currency,
        "version": APP_VERSION,
    }
