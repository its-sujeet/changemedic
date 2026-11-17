"""Prometheus metrics for ChangeMedic itself.

The default `/metrics` endpoint exposed process and Python runtime numbers; a
control plane also needs to answer "how many incidents, how slow is the pipeline,
what fraction of remediations worked". These counters are the Grafana admin
dashboard's data source. Label values are bounded by design: route templates,
not request paths with incident ids in them.
"""

from __future__ import annotations

from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter(
    "cm_http_requests_total",
    "HTTP requests handled by ChangeMedic",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "cm_http_request_duration_seconds",
    "HTTP request duration by route template",
    ["method", "route"],
)
INCIDENTS = Counter(
    "cm_incidents_total",
    "Incidents created, by project, severity and trigger",
    ["project", "severity", "source"],
)
STAGES = Histogram(
    "cm_pipeline_stage_duration_seconds",
    "Pipeline stage duration",
    ["stage"],
)
REMEDIATIONS = Counter(
    "cm_remediation_actions_total",
    "Remediation outcomes",
    ["project", "action", "status"],
)
PULSES = Counter(
    "cm_pulse_probes_total",
    "Live pulse measurements, by result",
    ["project", "result"],
)
MONITOR_CHECKS = Counter(
    "cm_monitor_checks_total",
    "Built-in background probe checks",
    ["project", "result"],
)
DEPLOYMENTS = Counter(
    "cm_deployments_total",
    "Deployments reported to the ledger",
    ["project", "status"],
)
WEBHOOKS = Counter(
    "cm_webhooks_total",
    "Inbound webhook events",
    ["kind", "result"],
)

STAGE_NAMES = {
    1: "trigger",
    2: "collect",
    3: "correlate",
    4: "hypothesize",
    5: "capsule",
    6: "reproduce",
    7: "remediate",
    8: "verify",
}
