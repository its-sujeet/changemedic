"""Alerts and notifications are scoped to the viewer's projects."""

from __future__ import annotations

from changemedic.auth import Actor
from changemedic.config import Settings
from changemedic.incidents import create_incident
from changemedic.models import ProjectMember, User


def alert_payload():
    return {
        "data": {
            "alerts": [
                {
                    "state": "firing",
                    "labels": {
                        "alertname": "HighErrorRate",
                        "service": "payments-api",
                        "namespace": "demo",
                        "severity": "warning",
                    },
                    "annotations": {"summary": "payments-api 5xx"},
                    "startsAt": "2026-11-28T10:00:00Z",
                    "fingerprint": "a1",
                },
                {
                    "state": "pending",
                    "labels": {
                        "alertname": "PodOOMKilled",
                        "service": "checkout-api",
                        "namespace": "demo",
                        "severity": "critical",
                    },
                    "annotations": {"summary": "checkout-api oom"},
                    "startsAt": "2026-11-28T10:01:00Z",
                    "fingerprint": "a2",
                },
            ]
        }
    }


def make_client(db, email="alert-client@example.com"):
    """Postgres enforces the user FK that SQLite lets slide: create a real user."""
    user = User(email=email, password_hash="x", role="client")
    db.add(user)
    db.commit()
    db.refresh(user)
    return Actor(id=user.id, email=user.email, role="client")


def test_admin_sees_every_alert(db):
    from changemedic.alerts import collect
    from changemedic.models import Project
    from changemedic.projects import ensure_default_project

    ensure_default_project(db)
    db.add(Project(id="checkout-api-demo", service="checkout-api", namespace="demo", environment="demo"))
    db.commit()
    out = collect(Actor.system(), Settings(prometheus_url="http://p.test"), get=lambda *a, **k: alert_payload(), db=db)
    assert out["available"] is True
    assert out["counts"] == {"firing": 1, "pending": 1}
    assert {a["project_id"] for a in out["alerts"]} == {"payments-api-demo", "checkout-api-demo"}


def test_client_sees_only_invited_project_alerts(db):
    from changemedic.alerts import collect
    from changemedic.projects import ensure_default_project

    default_id = ensure_default_project(db).id
    client = make_client(db, "alert-scope@example.com")
    db.add(ProjectMember(user_id=client.id, project_id=default_id))
    db.commit()
    out = collect(client, Settings(prometheus_url="http://p.test"), get=lambda *a, **k: alert_payload(), db=db)
    assert {a["project_id"] for a in out["alerts"]} == {default_id}
    assert out["counts"] == {"firing": 1, "pending": 0}


def test_alert_outage_is_reported_without_raising(db):
    from changemedic.alerts import collect

    def boom(path, params=None):
        raise ConnectionError("prom down")

    out = collect(Actor.system(), Settings(prometheus_url="http://p.test"), get=boom, db=db)
    assert out["available"] is False
    assert "ConnectionError" in out["detail"]
    assert out["alerts"] == []


def test_notifications_are_scoped_to_projects(db):
    from changemedic.notifications import collect
    from changemedic.projects import ensure_default_project

    default_id = ensure_default_project(db).id
    create_incident(
        db,
        project_id=default_id,
        service="payments-api",
        namespace="demo",
        title="payments-api is failing",
        trigger_source="monitor",
        alert_fingerprint="n1",
    )
    client_actor = make_client(db, "notify-scope@example.com")
    db.add(ProjectMember(user_id=client_actor.id, project_id=default_id))
    db.commit()

    client = collect(client_actor, db=db)
    assert client["notifications"]
    assert all(n["project_id"] == default_id for n in client["notifications"])

    other = collect(make_client(db, "no-access@example.com"), db=db)
    assert other["notifications"] == []
