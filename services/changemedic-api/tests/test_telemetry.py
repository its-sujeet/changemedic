"""The control plane exposes its own metrics, not just process numbers."""

from __future__ import annotations


def test_metrics_expose_changemedic_counters(client):
    client.get("/projects")
    client.post("/incidents", json={"project": "payments-api-demo", "title": "metrics test"})

    text = client.get("/metrics").text
    for name in (
        "cm_http_requests_total",
        "cm_http_request_duration_seconds",
        "cm_incidents_total",
        "cm_webhooks_total",
        "cm_deployments_total",
        "cm_pulse_probes_total",
        "cm_pipeline_stage_duration_seconds",
        "cm_remediation_actions_total",
    ):
        assert name in text, name
    # Route templates, not raw paths with ids: cardinality stays bounded.
    assert 'route="/projects"' in text
