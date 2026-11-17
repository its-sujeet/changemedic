"""Demo control endpoints: buttons that create the same events as the webhooks."""

from __future__ import annotations

import pytest

from changemedic.config import get_settings


@pytest.fixture(autouse=True)
def demo_enabled(monkeypatch, fresh_db):
    monkeypatch.setenv("CM_DEMO_CONTROLS_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_alert_button_creates_a_demo_incident(client):
    r = client.post("/demo/payments-api-demo/alert", json={"alert_name": "DemoAlert"})
    assert r.status_code == 200, r.text
    incident_id = r.json()["incident_id"]
    detail = client.get("/incidents/" + incident_id).json()
    assert detail["trigger_source"] == "demo"
    assert detail["alert_name"] == "DemoAlert"


def test_push_button_records_a_commit(client):
    r = client.post("/demo/payments-api-demo/push")
    assert r.status_code == 200, r.text
    sha = r.json()["sha"]
    commits = client.get("/projects/payments-api-demo/commits?limit=5").json()
    assert any(c["sha"] == sha for c in commits)


def test_deploy_button_writes_the_ledger(client):
    r = client.post("/demo/payments-api-demo/deploy", json={"helm_revision": 42})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 42


def test_break_and_heal_call_the_demo_app(monkeypatch, client):
    calls = []

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True}

    def post(url, json=None, timeout=None):
        calls.append((url, json))
        return Response()

    monkeypatch.setattr("changemedic.routers.demo.httpx.post", post)
    assert client.post("/demo/payments-api-demo/break").status_code == 200
    assert client.post("/demo/payments-api-demo/heal").status_code == 200
    assert [call[1]["fail_rate"] for call in calls] == [1, 0]
