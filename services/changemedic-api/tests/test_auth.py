"""Access control: login, invite-only signup, CSRF, project scoping, encryption."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from changemedic.config import get_settings
from changemedic.models import GitHubConnection

ADMIN_PASSWORD = "admin-secret-123"


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch, fresh_db):
    monkeypatch.setenv("CM_AUTH_ENABLED", "true")
    monkeypatch.setenv("CM_ADMIN_PASSWORD", ADMIN_PASSWORD)
    get_settings.cache_clear()
    from changemedic.auth import _login_attempts
    from changemedic.db import init_db

    _login_attempts.clear()
    init_db()  # seeds the admin now that auth is on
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
    body = r.json()
    assert body["user"]["role"] == "admin"
    return body["csrf_token"]


def test_projects_require_a_session(client):
    assert client.get("/projects").status_code == 401
    assert client.get("/auth/me").json() == {
        "authenticated": False,
        "auth_enabled": True,
        "user": None,
        "csrf_token": None,
    }
    # Webhooks stay reachable without a login; they use signatures instead.
    assert client.post("/webhooks/alertmanager", json={"version": "4", "status": "resolved", "alerts": []}).status_code == 200


def test_login_sets_a_cookie_and_csrf_is_required_for_writes(client):
    csrf = login(client)
    assert client.get("/projects").status_code == 200

    body = {"service": "orders-api", "namespace": "orders", "slug": "orders-auth"}
    assert client.post("/projects", json=body).status_code == 403  # no CSRF header
    r = client.post("/projects", json=body, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201, r.text
    assert client.get("/projects/orders-auth").status_code == 200


def test_wrong_password_is_rejected_and_ratelimited(client):
    for _ in range(5):
        r = client.post(
            "/auth/login",
            json={"email": "admin@changemedic.local", "password": "wrong-password"},
        )
        assert r.status_code == 401
    r = client.post(
        "/auth/login",
        json={"email": "admin@changemedic.local", "password": "wrong-password"},
    )
    assert r.status_code == 429


def test_client_sees_only_invited_projects(client):
    csrf = login(client)
    invite = client.post(
        "/auth/invites",
        json={"email": "dev@example.com", "role": "client", "project_ids": ["payments-api-demo"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]

    # A different TestClient is a different browser session.
    from changemedic.main import app

    with TestClient(app) as dev:
        bad = dev.post(
            "/auth/signup",
            json={"token": token, "email": "other@example.com", "password": "long-enough"},
        )
        assert bad.status_code == 400  # invite is for a specific email
        r = dev.post(
            "/auth/signup",
            json={"token": token, "email": "dev@example.com", "password": "long-enough"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["user"]["projects"] == ["payments-api-demo"]

        projects = dev.get("/projects").json()
        assert [p["id"] for p in projects] == ["payments-api-demo"]
        assert dev.get("/projects/orders-api-orders").status_code == 404
        assert dev.get("/incidents").json() == []
        assert dev.get("/projects/payments-api-demo/agent").status_code == 200


def test_logout_invalidates_the_session(client):
    csrf = login(client)
    assert client.get("/projects").status_code == 200
    assert client.post("/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/projects").status_code == 401


def test_stored_github_token_is_encrypted(client, db):
    csrf = login(client)
    r = client.put(
        "/projects/payments-api-demo/github",
        json={
            "repo": "acme/orders-api",
            "branch": "main",
            "workflow": "deploy.yml",
            "token": "ghp_encrypt_me",
            "secret": "s3cret",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    row = db.query(GitHubConnection).filter_by(project_id="payments-api-demo").one()
    assert row.token.startswith("enc:")
    assert row.secret.startswith("enc:")
    assert "ghp_encrypt_me" not in r.text
    assert "ghp_encrypt_me" not in client.get("/projects/payments-api-demo/github").text



def test_client_list_scopes_before_limit(client, db):
    """A small ?limit= must not hide a client's own incident behind newer rows
    that belong to a project the client cannot see."""
    from datetime import timedelta

    from changemedic.models import Incident

    csrf = login(client)
    for slug in ("checkout-api-demo", "payments-api-changemedic"):
        r = client.post(
            "/projects",
            json={"slug": slug, "service": slug, "namespace": "demo"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r.status_code == 201, r.text

    mine = client.post(
        "/incidents", json={"project": "checkout-api-demo", "title": "mine"},
        headers={"X-CSRF-Token": csrf},
    ).json()
    other = client.post(
        "/incidents", json={"project": "payments-api-changemedic", "title": "other"},
        headers={"X-CSRF-Token": csrf},
    ).json()

    # Make the invisible incident strictly newest so the old code's
    # order-by -> limit -> filter path would return an empty list.
    rows = {r.id: r for r in db.query(Incident).filter(Incident.id.in_([mine["id"], other["id"]])).all()}
    rows[other["id"]].created_at = rows[mine["id"]].created_at + timedelta(seconds=5)
    db.commit()

    invite = client.post(
        "/auth/invites",
        json={"email": "dev@example.com", "role": "client", "project_ids": ["checkout-api-demo"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]

    from changemedic.main import app

    with TestClient(app) as dev:
        assert dev.post(
            "/auth/signup",
            json={"token": token, "email": "dev@example.com", "password": "long-enough"},
        ).status_code == 200
        latest = dev.get("/incidents?limit=1").json()
        assert [i["id"] for i in latest] == [mine["id"]]
