from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("DB_URL", "postgresql://demo:demo@localhost:5432/payments")
    monkeypatch.setenv("FEE_BPS", "250")
    monkeypatch.setenv("MAX_TOTAL", "10000")
    import payments_api.main as main

    importlib.reload(main)
    return TestClient(main.app)


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_readyz_requires_db_url(client, monkeypatch):
    assert client.get("/readyz").status_code == 200
    monkeypatch.delenv("DB_URL")
    import payments_api.main as main

    importlib.reload(main)
    assert TestClient(main.app).get("/readyz").status_code == 503


def test_charge_fee_is_basis_points(client):
    r = client.post("/charge", json={"amount": 1000, "currency": "USD"})
    assert r.status_code == 200
    body = r.json()
    assert body["fee"] == 25.0
    assert body["total"] == 1025.0


def test_charge_rejects_invalid_amount(client):
    assert client.post("/charge", json={"amount": -5}).status_code == 422


def test_charge_cap(client):
    """Correct code keeps a 5000 charge under the 10000 cap."""
    r = client.post("/charge", json={"amount": 5000, "currency": "USD"})
    assert r.status_code == 200
    assert r.json()["total"] == 5125.0


def test_buggy_variant_is_a_real_regression():
    """The v1.1.0 snapshot must actually exceed MAX_TOTAL for amount=5000."""
    path = Path(__file__).resolve().parents[1] / "variants" / "v1.1.0" / "fee.py"
    spec = importlib.util.spec_from_file_location("fee_v110", path)
    fee_v110 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fee_v110)

    assert round(5000 + 5000 * 250 / 10000, 2) == 5125.0
    buggy_total = fee_v110.compute_total(5000, 250)
    assert buggy_total == 17500.0
    assert buggy_total > 10000


def test_metrics_expose_request_series(client):
    client.get("/healthz")
    body = client.get("/metrics").text
    assert 'http_requests_total{method="GET",path="/healthz",status="200"}' in body
    assert "http_request_duration_seconds_bucket" in body


def test_demo_frontend_is_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Checkout demo" in r.text
    assert "/charge" in r.text
