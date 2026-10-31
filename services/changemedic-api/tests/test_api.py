from __future__ import annotations


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["mode"] == "assist"


def test_deploy_webhook_creates_ledger_rows(client):
    for rev, tag in ((7, "1.0.0"), (8, "1.1.0")):
        r = client.post(
            "/webhooks/deploy",
            json={
                "service": "payments-api",
                "namespace": "demo",
                "image": f"ghcr.io/acme/payments:{tag}",
                "helm_revision": rev,
                "commit_sha": f"c{rev}",
            },
        )
        assert r.status_code == 201, r.text
    body = r.json()
    assert body["helm_revision"] == 8
    assert body["is_last_good"] is False


def test_alertmanager_creates_and_dedupes_incident(client):
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "PaymentsApiDown",
                    "severity": "critical",
                    "service": "payments-api",
                    "namespace": "demo",
                },
                "annotations": {"summary": "payments-api has no ready replicas"},
                "fingerprint": "abc123",
            }
        ],
    }
    first = client.post("/webhooks/alertmanager", json=payload).json()
    assert len(first["created"]) == 1

    second = client.post("/webhooks/alertmanager", json=payload).json()
    assert second["created"] == []
    assert second["deduped"] == first["created"]

    incident_id = first["created"][0]
    detail = client.get(f"/incidents/{incident_id}").json()
    assert detail["status"] in ("investigated", "investigating")
    assert detail["alert_name"] == "PaymentsApiDown"
    assert len(detail["stages"]) == 8
    assert detail["stages"][0]["status"] == "done"
    # the investigation ran inline (TestClient drains background tasks)
    assert detail["stages"][1]["status"] == "done"


def test_resolved_alerts_are_ignored(client):
    payload = {
        "status": "resolved",
        "alerts": [{"status": "resolved", "labels": {"alertname": "X"}, "fingerprint": "z"}],
    }
    assert client.post("/webhooks/alertmanager", json=payload).json()["created"] == []


def test_manual_incident_and_404s(client):
    r = client.post("/incidents", json={"title": "manual check"})
    assert r.status_code == 201
    incident_id = r.json()["id"]

    detail = client.get(f"/incidents/{incident_id}").json()
    assert detail["status"] == "investigated"
    assert client.get("/incidents/inc-nope").status_code == 404

    capsule = client.get(f"/incidents/{incident_id}/capsule")
    assert capsule.status_code == 200
    assert capsule.json()["integrity"]["manifest"] == "manifest.sha256"
    assert capsule.json()["reproduction"]["status"] == "not_attempted"


def test_reproduce_requires_a_fault_class(client):
    incident_id = client.post("/incidents", json={}).json()["id"]
    r = client.post(f"/incidents/{incident_id}/reproduce")
    assert r.status_code == 409
    assert "fault class" in r.json()["detail"]


def test_report_endpoint_returns_markdown(client):
    incident_id = client.post("/incidents", json={"title": "report check"}).json()["id"]
    response = client.get(f"/incidents/{incident_id}/report")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    body = response.text
    assert f"# Incident {incident_id}" in body
    assert "## Evidence integrity" in body
    assert "**verified**" in body


def test_report_endpoint_404_without_a_capsule(client):
    assert client.get("/incidents/inc-nope/report").status_code == 404


def test_dashboard_is_served_at_the_root(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "ChangeMedic" in response.text
    # No CDN, no build step: the console has to work in a closed cluster.
    assert "cdn." not in response.text
    assert "<script src=" not in response.text


def test_api_summary_survives_the_dashboard(client):
    payload = client.get("/api").json()
    assert payload["service"] == "changemedic"
    assert "/incidents" in payload["endpoints"]


def test_capsule_archive_carries_its_own_manifest(client):
    """Evidence has to travel: one file, verifiable without this service."""
    import io
    import tarfile

    incident_id = client.post("/incidents", json={"title": "archive check"}).json()["id"]
    response = client.get(f"/incidents/{incident_id}/capsule.tar.gz")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/gzip"
    assert f'{incident_id}.tar.gz' in response.headers["content-disposition"]

    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as archive:
        names = archive.getnames()
        assert f"{incident_id}/manifest.sha256" in names
        assert f"{incident_id}/capsule.json" in names
        assert f"{incident_id}/summary.json" in names
        # Every entry is prefixed with the incident id, so unpacking cannot
        # scatter files into the recipient's working directory.
        assert all(name.startswith(f"{incident_id}/") for name in names)


def test_capsule_archive_404_without_a_capsule(client):
    assert client.get("/incidents/inc-nope/capsule.tar.gz").status_code == 404
