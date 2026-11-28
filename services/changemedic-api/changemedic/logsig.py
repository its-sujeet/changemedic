"""Bounded Loki log-signature readings for the correlator.

A deploy can look healthy in pod state while a new exception signature appears
in the logs. This reads a small set of fixed signatures in a short window; it
does not open incidents and it never puts raw log lines in the capsule.
"""

from __future__ import annotations

from typing import Any

import httpx

from .config import Settings

SIGNATURES = ("panic", "Traceback", "status=500", "exception")


def _http_get(url: str, timeout: float):
    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        r = httpx.get(url.rstrip("/") + path, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()

    return get


def detect(
    namespace: str,
    service: str,
    settings: Settings,
    *,
    get: Any = None,
    window: str = "10m",
) -> dict[str, Any]:
    if not settings.loki_url:
        return {"available": False, "signatures": {}, "detail": "Loki is not configured"}
    getter = get or _http_get(settings.loki_url, 4.0)
    signatures: dict[str, int] = {}
    for name in SIGNATURES:
        expr = (
            f'sum(count_over_time({{namespace="{namespace}"}} |= "{name}" [{window}]))'
        )
        try:
            payload = getter("/loki/api/v1/query", {"query": expr})
            hits = sum(
                float(x.get("value", [0, 0])[1])
                for x in (payload.get("data") or {}).get("result") or []
            )
            signatures[name] = int(hits)
        except Exception as exc:  # noqa: BLE001 - an outage is a bounded reading
            return {
                "available": False,
                "signatures": signatures,
                "detail": f"{type(exc).__name__}: {exc}",
            }
    return {
        "available": True,
        "signatures": signatures,
        "window": window,
        "service": service,
        "new_error_signature": any(v > 0 for v in signatures.values()),
    }
