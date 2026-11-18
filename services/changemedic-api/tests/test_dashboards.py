"""The console's dashboards: scoped to the viewer, and never to the URL.

A developer must see their own project and nothing else; an admin must see the
control plane. These tests check the scope is built from the project row (not
from a query parameter), that the admin panel is not reachable by a client, and
that a Prometheus outage degrades instead of failing the page.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from changemedic.config import get_settings

ADMIN_PASSWORD = "admin-secret-123"


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch, fresh_db):
    monkeypatch.setenv("CM_AUTH_ENABLED", "true")
    monkeypatch.setenv("CM_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("CM_PROMETHEUS_URL", "http://prom.test:9090")
    get_settings.cache_clear()
    from changemedic.auth import _login_attempts
    from changemedic.db import init_db

    _login_attempts.clear()
    init_db()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def client():
    from changemedic.main import app

    with TestClient(app) as c:
        yield c


def login(c: TestClient) -> str:
    r = c.post("/auth/login", json={"email": "admin@changemedic.local", "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["csrf_token"]


def invite(c: TestClient, email: str, projects: list[str]) -> TestClient:
    """A second browser session, signed in as a client for those projects."""
    csrf = login(c)
    r = c.post(
        "/auth/invites",
        json={"email": email, "role": "client", "project_ids": projects},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    from changemedic.main import app

    dev = TestClient(app)
    dev.__enter__()
    signup = dev.post(
        "/auth/signup", json={"token": token, "email": email, "password": "long-enough"}
    )
    assert signup.status_code == 200, signup.text
    return dev


@pytest.fixture()
def prom(monkeypatch):
    """Record every PromQL sent to Prometheus, and answer with one series."""
    queries: list[str] = []

    def fake(url: str, timeout: float = 4.0):
        def get(path: str, params: dict[str, str]):
            assert path == "/api/v1/query_range"
            queries.append(params["query"])
            return {
                "data": {
                    "result": [
                        {
                            "metric": {"status": "200"},
                            "values": [[1_700_000_000, "1.5"], [1_700_000_060, "2.5"]],
                        }
                    ]
                }
            }

        return get

    import changemedic.dashboards as module

    monkeypatch.setattr(module, "_http_range_getter", fake)
    return queries


def test_project_dashboard_queries_come_from_the_project_row(client, prom):
    login(client)
    r = client.get("/dashboards/projects/payments-api-demo")
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["available"] is True
    assert body["window"] == "1h"
    assert len(body["panels"]) == 10
    requests = next(p for p in body["panels"] if p["key"] == "requests")
    assert requests["series"][0] == {
        "label": "200",
        "points": [[1_700_000_000.0, 1.5], [1_700_000_060.0, 2.5]],
        "current": 2.5,
    }

    # Every workload query is pinned to this project's namespace and service…
    workload = [q for q in prom if "http_requests_total" in q or "kube_deployment" in q]
    assert workload
    assert all('namespace="demo"' in q for q in workload)
    assert all('pod=~"payments-api-.*"' in q or 'deployment=~"payments-api"' in q for q in workload)
    # …and the record panels to its project id, never another one.
    record = [q for q in prom if "cm_" in q]
    assert record and all('project="payments-api-demo"' in q for q in record)


def test_a_client_cannot_read_a_project_they_were_not_invited_to(client, prom):
    dev = invite(client, "dev@example.com", ["payments-api-demo"])
    try:
        csrf = login(client)
        created = client.post(
            "/projects",
            json={"service": "orders-api", "namespace": "orders", "slug": "orders-api-orders"},
            headers={"X-CSRF-Token": csrf},
        )
        assert created.status_code == 201, created.text

        assert dev.get("/dashboards/projects/orders-api-orders").status_code == 404
        assert dev.get("/dashboards/projects/payments-api-demo").status_code == 200
    finally:
        dev.__exit__(None, None, None)


def test_the_control_plane_dashboard_is_admin_only(client, prom):
    dev = invite(client, "dev2@example.com", ["payments-api-demo"])
    try:
        assert dev.get("/dashboards/control-plane").status_code == 403
        assert dev.get("/dashboards/projects/payments-api-demo").status_code == 200
    finally:
        dev.__exit__(None, None, None)

    login(client)
    r = client.get("/dashboards/control-plane")
    assert r.status_code == 200, r.text
    assert len(r.json()["panels"]) == 9
    assert any("cm_incidents_total" in q for q in prom)


def test_without_prometheus_the_dashboard_says_so_instead_of_failing(client, monkeypatch):
    monkeypatch.setenv("CM_PROMETHEUS_URL", "")
    get_settings.cache_clear()
    login(client)
    r = client.get("/dashboards/projects/payments-api-demo")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False
    assert "CM_PROMETHEUS_URL" in body["detail"]
    assert body["panels"] == []


def test_a_prometheus_outage_is_a_panel_detail_not_a_500(client, monkeypatch):
    import httpx

    import changemedic.dashboards as module

    def boom(url: str, timeout: float = 4.0):
        def get(path: str, params: dict[str, str]):
            raise httpx.ConnectError("connection refused")

        return get

    monkeypatch.setattr(module, "_http_range_getter", boom)
    login(client)
    r = client.get("/dashboards/control-plane")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False
    assert "ConnectError" in body["detail"]
    assert len(body["panels"]) == 9


def test_a_stored_name_that_cannot_be_quoted_is_refused_not_interpolated():
    """Namespace comes from the database, but a bad row must not become PromQL."""
    from changemedic.dashboards import project_panels

    with pytest.raises(ValueError):
        project_panels(namespace='demo", pod=~".*', service="payments-api", project="x")


def test_window_parsing_is_bounded():
    from changemedic.dashboards import _seconds

    assert _seconds("1h", default=1) == 3600
    assert _seconds("30m", default=1) == 1800
    assert _seconds("", default=42) == 42
    assert _seconds("nonsense", default=42) == 42
    assert _seconds("1000h", default=42) == 42  # longer than any sane dashboard
    assert _seconds("-5m", default=42) == 42


def test_a_step_that_would_drown_prometheus_is_widened(client, monkeypatch):
    """`window=24h&step=1s` is 86,400 points per panel. It must not be forwarded."""
    from changemedic import dashboards as module

    sent: list[dict[str, str]] = []

    def fake(url: str, timeout: float = 4.0):
        def get(path: str, params: dict[str, str]):
            sent.append(params)
            return {"data": {"result": []}}

        return get

    monkeypatch.setattr(module, "_http_range_getter", fake)
    login(client)
    r = client.get("/dashboards/control-plane", params={"window": "24h", "step": "1s"})
    assert r.status_code == 200, r.text
    body = r.json()
    # 24 h / 2400 points -> the smallest whole second that fits, and it is echoed
    assert body["window"] == "24h"
    assert body["step"] == "36s"
    assert {p["step"] for p in sent} == {"36s"}
    assert body["available"] is True  # answered, just empty


def test_a_window_prometheus_cannot_parse_is_reported_as_the_window_drawn(client, monkeypatch):
    from changemedic import dashboards as module

    def fake(url: str, timeout: float = 4.0):
        def get(path: str, params: dict[str, str]):
            return {"data": {"result": []}}

        return get

    monkeypatch.setattr(module, "_http_range_getter", fake)
    login(client)
    body = client.get("/dashboards/control-plane", params={"window": "7d"}).json()
    assert body["window"] == "1h"  # `d` is not a unit this parses; do not echo a lie


def test_an_unparseable_step_falls_back_instead_of_failing(client, monkeypatch):
    from changemedic import dashboards as module

    sent: list[dict[str, str]] = []

    def fake(url: str, timeout: float = 4.0):
        def get(path: str, params: dict[str, str]):
            sent.append(params)
            return {"data": {"result": []}}

        return get

    monkeypatch.setattr(module, "_http_range_getter", fake)
    login(client)
    body = client.get("/dashboards/control-plane", params={"step": "1e9"}).json()
    assert body["step"] == "60s"
    assert {p["step"] for p in sent} == {"60s"}


def test_a_project_row_with_an_impossible_namespace_is_reported_not_interpolated(client):
    """The row is trusted for scope, not for syntax: a bad one degrades the page."""
    from changemedic.db import SessionLocal
    from changemedic.models import Project

    with SessionLocal() as db:
        db.add(
            Project(
                id="quoted-project",
                name="Quoted",
                service="checkout-api",
                namespace='demo", pod=~".*',
                environment="demo",
            )
        )
        db.commit()

    login(client)
    r = client.get("/dashboards/projects/quoted-project")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is False
    assert "unsafe namespace" in body["detail"]
    assert body["panels"] == []
