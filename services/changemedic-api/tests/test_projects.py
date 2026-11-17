"""Projects: the registry, its guards, and the paths that create one."""

from __future__ import annotations

import pytest

# -- seeding ------------------------------------------------------------------


def test_default_project_is_seeded_from_the_watched_workload(client):
    projects = client.get("/projects").json()
    assert len(projects) == 1
    project = projects[0]
    assert project["service"] == "payments-api"
    assert project["namespace"] == "demo"
    assert project["id"] == "payments-api-demo"
    # The bootstrapped project keeps the demo workload's probe, so a
    # single-project install measures exactly what it measured before.
    assert project["probe"]["method"] == "POST"
    assert project["probe"]["path"] == "/charge"
    assert "allowed_namespaces" in project["policies"]


# -- create -------------------------------------------------------------------


def test_create_project_with_probe_and_namespace_scoped_policies(client):
    r = client.post(
        "/projects",
        json={
            "name": "Orders",
            "slug": "orders",
            "service": "orders-api",
            "namespace": "orders",
            "environment": "production",
            "probe": {"method": "GET", "path": "/healthz", "requests": 10},
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id"] == "orders"
    assert body["environment"] == "production"
    assert body["probe"]["path"] == "/healthz"
    assert body["probe"]["requests"] == 10

    # The policy document is copied from the reference rules and scoped to this
    # project's namespace: adding a project must not widen another's guardrails.
    assert "allowed_namespaces:\n  - orders" in body["policies"]
    assert "fault_class: oom_killed" in body["policies"]


def test_create_project_without_a_probe_does_not_inherit_the_demo_probe(client):
    r = client.post("/projects", json={"service": "billing", "namespace": "billing"})
    assert r.status_code == 201, r.text
    assert r.json()["probe"] is None


def test_duplicate_slug_is_rejected(client):
    first = client.post(
        "/projects", json={"slug": "orders", "service": "orders-api", "namespace": "orders"}
    )
    assert first.status_code == 201
    second = client.post(
        "/projects", json={"slug": "orders", "service": "orders-api", "namespace": "orders"}
    )
    assert second.status_code == 409


def test_unsafe_probe_is_rejected(client):
    for probe in (
        {"method": "TRACE", "path": "/healthz"},
        {"path": "healthz"},
        {"path": "/healthz", "requests": 0},
        {"path": "/healthz", "expect_status_below": 42},
    ):
        r = client.post(
            "/projects",
            json={"service": "x", "namespace": "x", "slug": "x", "probe": probe},
        )
        assert r.status_code == 422, probe


def test_unparseable_policies_are_rejected(client):
    r = client.post(
        "/projects",
        json={
            "service": "x",
            "namespace": "x",
            "policies": "version: 1\npolicies:\n  - action: rollback_release\n",
        },
    )
    assert r.status_code == 422


def test_missing_probe_json_is_reported_not_guessed(client):
    r = client.post(
        "/projects",
        json={"service": "x", "namespace": "x", "probe_json": "{not json"},
    )
    assert r.status_code == 422
    assert "not valid JSON" in r.json()["detail"]


# -- patch / delete -----------------------------------------------------------


def test_patch_updates_probe_and_disables(client):
    client.post("/projects", json={"slug": "p1", "service": "s", "namespace": "n"})

    r = client.patch("/projects/p1", json={"probe": {"method": "GET", "path": "/ready"}})
    assert r.status_code == 200
    assert r.json()["probe"]["path"] == "/ready"

    r = client.patch("/projects/p1", json={"enabled": False})
    assert r.json()["enabled"] is False

    r = client.patch("/projects/p1", json={"probe": {"path": "nope"}})
    assert r.status_code == 422


def test_delete_refuses_while_incidents_exist(client):
    client.post("/projects", json={"slug": "busy", "service": "busy", "namespace": "busy"})
    created = client.post("/incidents", json={"project": "busy", "title": "kaboom"}).json()
    assert created["project_id"] == "busy"

    r = client.delete("/projects/busy")
    assert r.status_code == 409
    assert "disable" in r.json()["detail"]

    client.post("/projects", json={"slug": "idle", "service": "idle", "namespace": "idle"})
    assert client.delete("/projects/idle").status_code == 204
    assert client.get("/projects/idle").status_code == 404


def test_unknown_project_is_404(client):
    assert client.get("/projects/nope").status_code == 404
    assert client.patch("/projects/nope", json={"name": "x"}).status_code == 404
    assert client.delete("/projects/nope").status_code == 404


# -- events create projects ---------------------------------------------------


def test_deploy_auto_registers_an_unseen_service(client):
    r = client.post(
        "/webhooks/deploy",
        json={
            "service": "ledger-api",
            "namespace": "ledger",
            "image": "ghcr.io/acme/ledger:1.0.0",
            "helm_revision": 4,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["project_id"] == "ledger-api-ledger"

    project = client.get("/projects/ledger-api-ledger").json()
    assert project["service"] == "ledger-api"
    assert project["namespace"] == "ledger"
    assert project["probe"] is None

    again = client.post(
        "/webhooks/deploy",
        json={
            "service": "ledger-api",
            "namespace": "ledger",
            "image": "ghcr.io/acme/ledger:1.0.1",
            "helm_revision": 5,
        },
    )
    assert again.json()["project_id"] == "ledger-api-ledger"


def test_deploy_for_an_unknown_explicit_project_is_404(client):
    r = client.post(
        "/webhooks/deploy",
        json={"project": "ghost", "service": "payments-api", "namespace": "demo", "image": "x:1"},
    )
    assert r.status_code == 404


def test_alert_label_selects_the_project(client):
    client.post(
        "/projects",
        json={"slug": "orders", "service": "orders-api", "namespace": "orders"},
    )
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "OrdersDown",
                    "project": "orders",
                    "service": "orders-api",
                    "namespace": "orders",
                },
                "fingerprint": "orders-1",
            }
        ]
    }
    created = client.post("/webhooks/alertmanager", json=payload).json()["created"]
    assert len(created) == 1
    detail = client.get(f"/incidents/{created[0]}").json()
    assert detail["project_id"] == "orders"
    assert detail["service"] == "orders-api"


def test_alert_for_an_unknown_explicit_project_is_404(client):
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "X", "project": "ghost"},
                "fingerprint": "ghost-1",
            }
        ]
    }
    assert client.post("/webhooks/alertmanager", json=payload).status_code == 404


# -- scoping ------------------------------------------------------------------


def test_incidents_are_filtered_by_project(client):
    client.post("/projects", json={"slug": "orders", "service": "orders-api", "namespace": "orders"})

    default = client.post("/incidents", json={"title": "on demo"}).json()
    other = client.post("/incidents", json={"project": "orders", "title": "on orders"}).json()

    assert default["project_id"] == "payments-api-demo"
    assert other["project_id"] == "orders"

    mine = client.get("/incidents?project=orders").json()
    assert [i["id"] for i in mine] == [other["id"]]

    everything = client.get("/incidents").json()
    assert {i["id"] for i in everything} >= {default["id"], other["id"]}


def test_ledgers_are_separate_between_projects(client):
    client.post("/projects", json={"slug": "orders", "service": "orders-api", "namespace": "orders"})
    for project, rev in ((None, 2), ("orders", 9)):
        body = {
            "service": "orders-api",
            "namespace": "orders",
            "image": f"ghcr.io/acme/orders:{rev}",
            "helm_revision": rev,
        }
        if project:
            body["project"] = project
        assert client.post("/webhooks/deploy", json=body).status_code == 201

    # The auto-registered project and the explicitly named one are the same
    # (service, namespace) pair, so the ledger must not fork in two.
    projects = {p["id"]: p for p in client.get("/projects").json()}
    assert "orders" in projects
    assert projects["orders"]["last_good_revision"] == 2


# -- policies -----------------------------------------------------------------


def test_each_project_gets_its_own_namespace_allowlist(db):
    from changemedic.projects import policies_for, register

    first = register(db, name="A", service="a-api", namespace="demo")
    second = register(db, name="B", service="b-api", namespace="payments-prod")

    assert policies_for(db, first).allows_namespace("demo")
    assert not policies_for(db, first).allows_namespace("payments-prod")
    assert policies_for(db, second).allows_namespace("payments-prod")
    assert not policies_for(db, second).allows_namespace("demo")


def test_a_project_policy_document_overrides_the_reference_rules(db):
    from changemedic.projects import policies_for, register

    project = register(
        db,
        name="Locked",
        service="locked",
        namespace="lock-ns",
        policies=(
            "version: 1\n"
            "guardrails:\n"
            "  allowed_namespaces: [lock-ns]\n"
            "policies:\n"
            "  - match: { fault_class: crash_loop }\n"
            "    action: rollback_release\n"
            "    autonomy: auto\n"
        ),
    )
    policies = policies_for(db, project)
    assert [p.fault_class for p in policies.policies] == ["crash_loop"]
    assert policies.for_fault("coderegression") is None


# -- check --------------------------------------------------------------------


@pytest.fixture()
def no_cluster(monkeypatch):
    monkeypatch.setattr(
        "changemedic.routers.projects._cluster_checks", lambda project: []
    )


def test_check_says_what_is_not_wired_up(client, no_cluster):
    client.post("/projects", json={"slug": "bare", "service": "bare", "namespace": "bare"})

    body = client.get("/projects/bare/check").json()
    checks = {c["name"]: c for c in body["checks"]}
    assert body["ok"] is False
    assert checks["probe"]["ok"] is False
    assert "no probe configured" in checks["probe"]["detail"]
    assert checks["policy"]["ok"] is True
    assert checks["ledger"]["ok"] is False
    assert "no deploys reported" in checks["ledger"]["detail"]


def test_check_passes_for_a_wired_project(client, no_cluster):
    client.post(
        "/projects",
        json={
            "slug": "wired",
            "service": "wired",
            "namespace": "wired",
            "probe": {"path": "/healthz"},
        },
    )
    client.post(
        "/webhooks/deploy",
        json={
            "project": "wired",
            "service": "wired",
            "namespace": "wired",
            "image": "ghcr.io/acme/wired:1",
            "helm_revision": 1,
        },
    )
    checks = {c["name"]: c for c in client.get("/projects/wired/check").json()["checks"]}
    assert checks["probe"]["ok"] is True
    assert checks["policy"]["ok"] is True
    # One deploy with nothing before it is the current revision, not last-good.
    assert checks["ledger"]["ok"] is False


# -- self-healing registration ------------------------------------------------


def test_investigate_registers_a_project_for_an_unassigned_incident(db):
    """An incident whose project was never written down still gets a project.

    Investigation is the one path every incident goes through, so it heals the
    registration: the ledger is scoped, the policy document exists, and the
    namespace allowlist is this project's rather than the process default.
    """
    from changemedic.incidents import create_incident
    from changemedic.models import Project
    from changemedic.pipeline import Snapshot, investigate

    incident = create_incident(
        db, service="ledger-api", namespace="ledger", title="queue backed up"
    )
    assert incident.project_id == ""

    investigate(db, incident, collector=lambda *args, **kwargs: Snapshot())

    assert incident.project_id == "ledger-api-ledger"
    project = db.get(Project, incident.project_id)
    assert (project.service, project.namespace) == ("ledger-api", "ledger")
    # No probe is invented for a service nobody described one for.
    assert project.probe_json == ""
    assert "allowed_namespaces:\n  - ledger" in project.policies_json


def test_an_existing_registration_is_not_replaced_by_investigate(db):
    from changemedic.incidents import create_incident
    from changemedic.pipeline import Snapshot, investigate
    from changemedic.projects import register

    project = register(
        db,
        name="Orders",
        service="orders-api",
        namespace="orders",
        probe={"method": "GET", "path": "/ready"},
    )
    incident = create_incident(db, service="orders-api", namespace="orders", title="slow")
    investigate(db, incident, collector=lambda *args, **kwargs: Snapshot())

    assert incident.project_id == project.id
    assert db.get(type(project), project.id).probe_json == project.probe_json


def test_registering_a_project_adopts_rows_recorded_before_projects_existed(db):
    from changemedic.ledger import record_deployment
    from changemedic.models import Deployment
    from changemedic.projects import register
    from changemedic.schemas import DeployEvent

    legacy = record_deployment(
        db,
        DeployEvent(
            service="legacy-api",
            namespace="legacy",
            image="ghcr.io/acme/legacy:1.0.0",
            helm_revision=3,
        ),
    )
    other = record_deployment(
        db,
        DeployEvent(
            service="someone-else",
            namespace="elsewhere",
            image="ghcr.io/acme/other:1.0.0",
            helm_revision=1,
        ),
    )
    assert legacy.project_id == ""

    project = register(db, name="Legacy", service="legacy-api", namespace="legacy")

    db.refresh(legacy)
    db.refresh(other)
    assert isinstance(legacy, Deployment)
    assert legacy.project_id == project.id
    # Adoption is scoped to the pair being registered: one team's history must
    # not be pulled into another project's ledger.
    assert other.project_id == ""
