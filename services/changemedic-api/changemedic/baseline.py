"""Per-project deviation observations (not incidents).

The watcher in `monitor.py` opens incidents. This module only *observes*: it
compares the last hour with the hour before it and reports sustained deviation
on request rate, error rate, p95 latency and restarts. An operator sees it on the
dashboard; nothing here calls `create_incident`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings

Getter = Any


@dataclass(frozen=True)
class Observation:
    metric: str
    current: float
    previous: float
    unit: str

    @property
    def ratio(self) -> float:
        if self.previous <= 0:
            return 0.0 if self.current <= 0 else float("inf")
        return self.current / self.previous

    def as_dict(self) -> dict[str, Any]:
        ratio = self.ratio
        return {
            "metric": self.metric,
            "current": round(self.current, 4),
            "previous": round(self.previous, 4),
            "ratio": None if ratio == float("inf") else round(ratio, 3),
            "unit": self.unit,
            "deviation": (
                "new activity" if ratio == float("inf")
                else "flat" if 0.8 <= ratio <= 1.25
                else "up" if ratio > 1.25
                else "down"
            ),
        }


def _http_get(url: str, timeout: float) -> Getter:
    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        response = httpx.get(url.rstrip("/") + path, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()

    return get


def _value(payload: dict[str, Any]) -> float:
    results = (payload.get("data") or {}).get("result") or []
    try:
        return sum(float(item.get("value", [0, 0])[1]) for item in results)
    except (TypeError, ValueError, IndexError):
        return 0.0


# Each query is scoped by the project's namespace/service from the DB row; the
# caller never supplies a selector.
QUERIES = (
    ("requests", 'sum(rate(http_requests_total{namespace="%s", pod=~"%s-.*"}[5m]))', "reqps"),
    (
        "error_rate",
        'sum(rate(http_requests_total{namespace="%s", pod=~"%s-.*", status=~"5.."}[5m])) '
        '/ clamp_min(sum(rate(http_requests_total{namespace="%s", pod=~"%s-.*"}[5m])), 0.001)',
        "percentunit",
    ),
    (
        "p95_latency",
        'histogram_quantile(0.95, sum by (le) (rate('
        'http_request_duration_seconds_bucket{namespace="%s", pod=~"%s-.*"}[5m])))',
        "s",
    ),
    (
        "restarts",
        'sum(increase(kube_pod_container_status_restarts_total{'
        'namespace="%s", pod=~"%s-.*"}[1h]))',
        "short",
    ),
)


def observe(
    project_id: str,
    namespace: str,
    service: str,
    settings: Settings,
    *,
    get: Getter | None = None,
    at: float | None = None,
) -> dict[str, Any]:
    import time

    now = time.time() if at is None else at
    getter = get or _http_get(settings.prometheus_url, 4.0)
    items: list[dict[str, Any]] = []
    for name, template, unit in QUERIES:
        if template.count("%s") == 4:
            expr = template % (namespace, service, namespace, service)
        else:
            expr = template % (namespace, service)
        try:
            previous = _value(getter("/api/v1/query", {"query": expr, "time": f"{now - 3600:.0f}"}))
            current = _value(getter("/api/v1/query", {"query": expr, "time": f"{now:.0f}"}))
        except Exception as exc:  # noqa: BLE001 - an outage is an observation, not an incident
            items.append({"metric": name, "unit": unit, "detail": f"{type(exc).__name__}: {exc}"})
            continue
        items.append(Observation(name, current, previous, unit).as_dict())
    return {
        "project_id": project_id,
        "source": "prometheus",
        "window": "compare last hour to the hour before",
        "observations": items,
    }
