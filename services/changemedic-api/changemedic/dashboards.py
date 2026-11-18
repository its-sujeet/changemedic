"""The dashboards the console renders, scoped by who is looking.

The Grafana dashboards in ``deploy/monitoring`` are the operator's view: one
click, full Grafana, every panel. They are also *shared* — the variables are
plain textboxes, so anyone who can open Grafana can retype them and read another
project's series. That is acceptable for an ops room and wrong as the developer
surface, where a client must only ever see the projects they were invited to.

So the console does not embed Grafana. It asks ChangeMedic for the same panels
over the same PromQL, and this module builds the queries from the *server's* view
of one project: the incident's ``namespace``, ``service`` and project id, never
from a request parameter. The scope check is ``auth.assert_project``; by the time
a query is built there is nothing left to override.

The panel set mirrors the two Grafana dashboards on purpose — same PromQL, so a
number that looks right in Grafana looks the same here.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from .config import Settings

# A day of window would be 1440 points at a one-minute step; an hour is what a
# developer wants when something just broke, and it keeps the payload small.
RANGE_WINDOW = "1h"
RANGE_STEP = "60s"

# Injected into tests; production uses httpx against CM_PROMETHEUS_URL.
RangeGetter = Callable[[str, dict[str, str]], dict[str, Any]]

# A PromQL string is built by substitution, so every substituted value has to be
# unable to break out of it. Kubernetes object names and project slugs are all
# lowercase alphanumerics with dashes/dots; anything else is refused rather than
# escaped, because a "service" that needs quotes is a bug, not a name.
_SAFE_NAME = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")

# Ordered by how much they say about a series. `pod` is deliberately absent: the
# replica hash is noise next to the container name.
_LABEL_KEYS = (
    "status",
    "stage",
    "route",
    "result",
    "severity",
    "project",
    "action",
    "event",
    "reason",
    "deployment",
    "container",
)


@dataclass(frozen=True)
class Query:
    expr: str
    label: str = ""


@dataclass(frozen=True)
class Panel:
    key: str
    title: str
    unit: str
    queries: tuple[Query, ...]
    description: str = ""


@dataclass
class PanelResult:
    panel: Panel
    series: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.panel.key,
            "title": self.panel.title,
            "unit": self.panel.unit,
            "description": self.panel.description,
            "series": self.series,
            "detail": self.detail,
        }


def _name(value: str, what: str) -> str:
    """Refuse anything that could change the meaning of a PromQL expression."""
    text = str(value or "").strip()
    if not _SAFE_NAME.match(text):
        raise ValueError(f"unsafe {what} for a PromQL selector: {value!r}")
    return text


# -- the panels ---------------------------------------------------------------


def project_panels(*, namespace: str, service: str, project: str) -> list[Panel]:
    """One project: its workload from the workload's own metrics, then its record."""
    ns = _name(namespace, "namespace")
    svc = _name(service, "service")
    pid = _name(project, "project")
    sel = f'namespace="{ns}", pod=~"{svc}-.*"'

    return [
        Panel(
            "requests",
            "Requests / s by status",
            "reqps",
            (
                Query(f"sum by (status) (rate(http_requests_total{{{sel}}}[1m]))"),
            ),
            "A code regression shows as 5xx climbing while the rest stays flat.",
        ),
        Panel(
            "error_rate",
            "Error rate",
            "percentunit",
            (
                Query(
                    "sum(rate(http_requests_total{"
                    f'{sel}, status=~"5.."}}[5m])) / clamp_min('
                    f"sum(rate(http_requests_total{{{sel}}}[5m])), 0.001)"
                ),
            ),
            "This is the series the code_regression rule reads.",
        ),
        Panel(
            "latency",
            "Latency p95 / p50",
            "s",
            (
                Query(
                    "histogram_quantile(0.95, sum by (le) (rate("
                    f"http_request_duration_seconds_bucket{{{sel}}}[5m])))",
                    "p95",
                ),
                Query(
                    "histogram_quantile(0.50, sum by (le) (rate("
                    f"http_request_duration_seconds_bucket{{{sel}}}[5m])))",
                    "p50",
                ),
            ),
        ),
        Panel(
            "restarts",
            "Container restarts",
            "short",
            (
                Query(
                    "sum by (container) (kube_pod_container_status_restarts_total{"
                    f"{sel}}})"
                ),
            ),
            "A restart between two deploys is a rollout, not a code change.",
        ),
        Panel(
            "memory",
            "Memory working set / limit",
            "bytes",
            (
                Query(
                    'sum by (container) (container_memory_working_set_bytes{'
                    f'{sel}, container!=""}})',
                    "working set",
                ),
                Query(
                    "sum by (container) (kube_pod_container_resource_limits{"
                    f'{sel}, resource="memory"}})',
                    "limit",
                ),
            ),
        ),
        Panel(
            "replicas",
            "Replicas available / desired",
            "short",
            (
                Query(
                    "kube_deployment_status_replicas_available{"
                    f'namespace="{ns}", deployment=~"{svc}"}}',
                    "available",
                ),
                Query(
                    f'kube_deployment_spec_replicas{{namespace="{ns}", deployment=~"{svc}"}}',
                    "desired",
                ),
            ),
        ),
        Panel(
            "incidents",
            "Incidents for this project",
            "short",
            (Query(f'sum by (severity, source) (increase(cm_incidents_total{{project="{pid}"}}[24h]))'),),
            "24 h. The same figure the console's incident list is built from.",
        ),
        Panel(
            "deploys",
            "Deploys reported",
            "short",
            (Query(f'sum by (status) (increase(cm_deployments_total{{project="{pid}"}}[24h]))'),),
        ),
        Panel(
            "pulse",
            "Live pulse results",
            "short",
            (Query(f'sum by (result) (increase(cm_pulse_probes_total{{project="{pid}"}}[24h]))'),),
        ),
        Panel(
            "remediations",
            "Remediation outcomes",
            "short",
            (Query(f'sum by (status) (increase(cm_remediation_actions_total{{project="{pid}"}}[24h]))'),),
        ),
    ]


def control_plane_panels() -> list[Panel]:
    """ChangeMedic itself: what the admin dashboard shows, for an admin only."""
    return [
        Panel(
            "http_route",
            "HTTP requests / s by route",
            "short",
            (Query("sum by (route) (rate(cm_http_requests_total[5m]))"),),
            "Route templates, not raw paths: no incident ids in the labels.",
        ),
        Panel(
            "http_p95",
            "HTTP p95 by route",
            "s",
            (
                Query(
                    "histogram_quantile(0.95, sum by (le, route) (rate("
                    "cm_http_request_duration_seconds_bucket[5m])))"
                ),
            ),
        ),
        Panel(
            "http_5xx",
            "HTTP 5xx / s",
            "reqps",
            (Query('sum(rate(cm_http_requests_total{status=~"5.."}[5m]))'),),
        ),
        Panel(
            "incidents",
            "Incidents by project",
            "short",
            (Query("sum by (project) (increase(cm_incidents_total[1h]))"),),
            "1 h. A flat line here is the point of the project.",
        ),
        Panel(
            "stages",
            "Pipeline stage p95",
            "s",
            (
                Query(
                    "histogram_quantile(0.95, sum by (le, stage) (rate("
                    "cm_pipeline_stage_duration_seconds_bucket[1h])))"
                ),
            ),
        ),
        Panel(
            "remediations",
            "Remediation actions",
            "short",
            (Query("sum by (status) (increase(cm_remediation_actions_total[1h]))"),),
        ),
        Panel(
            "webhooks",
            "Webhook events",
            "reqps",
            (Query("sum by (kind, result) (rate(cm_webhooks_total[5m]))"),),
        ),
        Panel(
            "pulses",
            "Live pulse probes",
            "short",
            (Query("sum by (project, result) (increase(cm_pulse_probes_total[15m]))"),),
            "15 m: probes are bursty, a longer window hides which project is failing.",
        ),
        Panel(
            "memory",
            "Control-plane memory",
            "bytes",
            (Query('process_resident_memory_bytes{job=~".*changemedic.*"}', "memory"),),
        ),
    ]


# -- execution ----------------------------------------------------------------


def _http_range_getter(url: str, timeout: float) -> RangeGetter:
    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        response = httpx.get(url.rstrip("/") + path, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()

    return get


def _legend(metric: dict[str, Any], fallback: str) -> str:
    parts = [str(metric[key]) for key in _LABEL_KEYS if metric.get(key)]
    if fallback and parts:
        return f"{fallback} · {' · '.join(parts)}"
    if parts:
        return " · ".join(parts)
    return fallback or "value"


def _series(payload: dict[str, Any], fallback: str) -> list[dict[str, Any]]:
    results = (payload.get("data") or {}).get("result") or []
    out: list[dict[str, Any]] = []
    for item in results:
        points: list[list[float]] = []
        for pair in item.get("values") or []:
            try:
                stamp, raw = pair[0], float(pair[1])
            except (IndexError, TypeError, ValueError):
                continue
            if math.isnan(raw) or math.isinf(raw):
                continue
            points.append([round(float(stamp), 3), round(raw, 6)])
        if not points:
            continue
        out.append(
            {
                "label": _legend(item.get("metric") or {}, fallback),
                "points": points,
                "current": points[-1][1],
            }
        )
    return out


def _range(expr: str, *, get: RangeGetter, start: float, end: float, step: str) -> dict[str, Any]:
    return get(
        "/api/v1/query_range",
        {"query": expr, "start": f"{start:.0f}", "end": f"{end:.0f}", "step": step},
    )


# The window and the step arrive from the browser, so they are arguments rather
# than trusted constants. They cannot change a query's meaning (the expression is
# built from the database), but they do decide how many points Prometheus is
# asked to produce: `window=7d&step=1s` is 604,800 points per panel, times 19
# panels, in one page load. That is a way to fall over a small cluster from a
# signed-in tab, so the step is normalised to whole seconds and widened until the
# request is bounded. The widened value is echoed back, so the chart's x-axis
# still describes what was drawn.
_STEP = re.compile(r"^(\d{1,6})(ms|s|m|h)$")
STEP_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
MAX_POINTS = 2400  # a 1 h window at 15 s, or a 24 h window at 1 min


def _step(step: str, *, default: str) -> tuple[str, float]:
    """Validate a Prometheus step and return it with its length in seconds."""
    text = str(step or "").strip()
    unit = _STEP.match(text)
    if unit is None:
        text = default
        unit = _STEP.match(text)
        if unit is None:  # the default is wrong, which is a programming error
            return "60s", 60.0
    value = float(unit.group(1)) * STEP_UNITS[unit.group(2)]
    if value <= 0:
        return "60s", 60.0
    return text, value


def _bounded_step(window_seconds: float, step: str, *, default: str) -> tuple[str, float]:
    """Widen the step until ``window / step`` fits in ``MAX_POINTS``."""
    text, seconds = _step(step, default=default)
    if window_seconds <= 0:
        return text, seconds
    if window_seconds / seconds > MAX_POINTS:
        seconds = math.ceil(window_seconds / MAX_POINTS)
        text = f"{seconds}s"
    return text, seconds


def _window(text: str, *, default: str = RANGE_WINDOW) -> tuple[str, float]:
    """Return the window that will actually be drawn, not the one asked for."""
    seconds = _seconds(text, default=0)
    if seconds <= 0:
        return default, _seconds(default, default=3600)
    return str(text).strip(), seconds


def collect(
    panels: Iterable[Panel],
    *,
    settings: Settings,
    window: str = RANGE_WINDOW,
    step: str = RANGE_STEP,
    get: RangeGetter | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Run every panel against Prometheus. Never raises: an outage is a result.

    ``window``/``step`` are strings because they are Prometheus arguments, not
    durations this process has to reason about; the browser only draws them. Both
    are normalised here: an unparseable value falls back to the default, and a
    step that would ask for more than ``MAX_POINTS`` per series is widened.
    """
    panels = list(panels)
    window, window_seconds = _window(window)
    step, _ = _bounded_step(window_seconds, step, default=RANGE_STEP)
    collected_at = datetime.now(UTC).isoformat(timespec="seconds")
    base = {
        "source": "prometheus",
        "window": window,
        "step": step,
        "collected_at": collected_at,
        "panels": [],
    }

    url = (settings.prometheus_url or "").strip()
    if not url:
        return {
            **base,
            "available": False,
            "detail": "Prometheus is not configured (CM_PROMETHEUS_URL is empty)",
        }

    end = time.time() if now is None else float(now)
    start = end - window_seconds
    get = get or _http_range_getter(url, timeout=4.0)

    results: list[PanelResult] = [PanelResult(panel) for panel in panels]

    def run(job: tuple[int, Query]) -> tuple[int, Query, dict[str, Any] | None, str]:
        index, query = job
        try:
            return index, query, _range(query.expr, get=get, start=start, end=end, step=step), ""
        except Exception as exc:  # noqa: BLE001 - a metrics outage is a normal outcome
            return index, query, None, f"{type(exc).__name__}: {exc}"

    jobs = [(i, q) for i, panel in enumerate(panels) for q in panel.queries]
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(run, jobs))

    failures: list[str] = []
    for index, query, payload, error in answers:
        if payload is None:
            failures.append(error)
            results[index].detail = error
            continue
        results[index].series.extend(_series(payload, query.label))

    answered = any(result.series for result in results) or not failures
    detail = "; ".join(dict.fromkeys(failures))
    return {
        **base,
        "available": answered,
        "detail": detail,
        "panels": [result.as_dict() for result in results],
    }


def _seconds(window: str, *, default: float) -> float:
    """`1h`, `30m`, `3600s` -> seconds. Kept small on purpose: one unit."""
    text = str(window or "").strip()
    if not text:
        return default
    unit = text[-1]
    factor = {"s": 1, "m": 60, "h": 3600}.get(unit)
    if factor is None:
        return default
    try:
        value = float(text[:-1])
    except ValueError:
        return default
    if value <= 0 or value * factor > 7 * 24 * 3600:
        return default
    return value * factor
