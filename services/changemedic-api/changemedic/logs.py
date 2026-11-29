"""Bounded Loki log retrieval for the console.

The correlator reads fixed signatures; this module shows the developer the
actual recent lines behind an incident so the dashboard is not just metrics.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from .config import Settings


def recent(
    namespace: str,
    service: str,
    settings: Settings,
    *,
    limit: int = 30,
    window: str = "30m",
    get: Any = None,
) -> dict[str, Any]:
    base = {"source": "loki", "namespace": namespace, "service": service, "lines": []}
    url = (settings.loki_url or "").strip()
    if not url:
        return {**base, "available": False, "detail": "Loki is not configured"}
    multiplier = {"s": 1, "m": 60, "h": 3600}.get(window[-1:], 60)
    try:
        seconds = int(window[:-1]) * multiplier
    except ValueError:
        seconds = 1800
    end = int(time.time())
    start = end - seconds
    query = f'{{namespace="{namespace}", pod=~"{service}-.*"}}'
    try:
        getter = get or (
            lambda path, params: httpx.get(
                url.rstrip("/") + path, params=params, timeout=4.0
            ).json()
        )
        payload = getter(
            "/loki/api/v1/query_range",
            {"query": query, "start": str(start), "end": str(end), "limit": str(limit * 3)},
        )
    except Exception as exc:  # noqa: BLE001 - outage is a result, not a 500
        return {**base, "available": False, "detail": f"{type(exc).__name__}: {exc}"}
    rows: list[dict[str, Any]] = []
    for stream in (payload.get("data") or {}).get("result") or []:
        labels = stream.get("stream") or {}
        pod = str(labels.get("pod") or "")
        container = str(labels.get("container") or "")
        for stamp, line in stream.get("values") or []:
            rows.append(
                {
                    "at": str(stamp),
                    "pod": pod,
                    "container": container,
                    "line": str(line)[:2000],
                }
            )
    def stamp(row: dict[str, Any]) -> int:
        try:
            return int(row["at"])
        except (TypeError, ValueError):
            return 0

    rows.sort(key=stamp, reverse=True)
    return {**base, "available": True, "detail": "", "lines": rows[:limit]}
