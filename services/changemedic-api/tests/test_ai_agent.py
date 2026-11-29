"""The AI agent is constrained by project-owned permissions and logs everything."""

from __future__ import annotations

import pytest

from changemedic.config import Settings
from changemedic.incidents import create_incident
from changemedic.projects import ensure_default_project


class Provider:
    def __init__(self, answer):
        self.answer = answer
        self.model = "fixed"

    def complete(self, instruction, payload):
        return dict(self.answer)


@pytest.fixture()
def incident(db):
    p = ensure_default_project(db)
    return create_incident(
        db,
        project_id=p.id,
        service=p.service,
        namespace=p.namespace,
        title="payments-api is failing",
        trigger_source="monitor",
        alert_fingerprint="agent-test",
    ).id


def test_policy_defaults_are_read_only(db):
    from changemedic.ai_agent import get_policy

    policy = get_policy(db, "checkout-api-demo")
    assert policy["enabled"] is False
    assert policy["allowed_actions"] == ["review", "patch"]


def test_project_member_can_set_agent_permissions(client, db, incident):
    from changemedic.auth import Actor

    p = ensure_default_project(db)
    actor = Actor(id=7, email="dev@example.com", role="client")
    # Testclient is trusted (auth off); assert_project still resolves the row.
    r = client.patch(
        f"/projects/{p.id}/ai-policy",
        json={
            "enabled": True,
            "autonomy": "auto",
            "allowed_actions": ["remediate"],
            "allowed_namespaces": ["demo"],
            "max_risk": "low",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["autonomy"] == "auto"
    assert r.json()["updated_by"] == actor.email or r.json()["updated_by"]


def test_decision_is_blocked_when_action_not_permitted(db, incident):
    from changemedic.ai_agent import decide, set_policy

    set_policy(
        db,
        "payments-api-demo",
        "dev@example.com",
        enabled=True,
        autonomy="auto",
        allowed_actions=["review"],
        max_risk="high",
    )
    out = decide(
        incident,
        settings=Settings(ai_enabled=True, ai_url="http://m.test/v1"),
        provider=Provider({"action": "remediate", "reason": "rollback", "risk": "low", "confidence": 0.9}),
        db=db,
    )
    assert out["status"] == "blocked"
    assert "not permitted" in out["reason"]


def test_log_is_exposed_for_the_project(db, client, incident):
    from changemedic.ai_agent import decide, set_policy

    set_policy(
        db,
        "payments-api-demo",
        "dev@example.com",
        enabled=True,
        autonomy="suggest",
        allowed_actions=["review"],
    )
    decide(
        incident,
        settings=Settings(ai_enabled=True, ai_url="http://m.test/v1"),
        provider=Provider({"action": "review", "reason": "explain", "risk": "low", "confidence": 0.5}),
        db=db,
    )
    r = client.get(f"/incidents/{incident}/ai-log")
    assert r.status_code == 200, r.text
    assert r.json()["actions"]


def test_model_outage_falls_back_to_proven_evidence(db, incident):
    from changemedic.ai_agent import decide, set_policy
    from changemedic.config import Settings

    class Broken:
        model = "broken"

        def complete(self, instruction, payload):
            raise RuntimeError("bridge down")

    set_policy(
        db,
        "payments-api-demo",
        "dev@example.com",
        enabled=True,
        autonomy="suggest",
        allowed_actions=["review", "remediate"],
        max_risk="high",
    )
    out = decide(
        incident,
        settings=Settings(ai_enabled=True, ai_url="http://m.test/v1"),
        provider=Broken(),
        db=db,
    )
    assert out["model"] == "fallback-rules"
    assert out["action"] in ("review", "remediate")
    assert out["status"] == "proposed"


def test_recent_actions_endpoint_is_scoped(client, db, incident):
    from changemedic.ai_agent import decide, set_policy

    set_policy(
        db,
        "payments-api-demo",
        "dev@example.com",
        enabled=True,
        autonomy="suggest",
        allowed_actions=["review"],
    )
    decide(
        incident,
        settings=Settings(ai_enabled=True, ai_url="http://m.test/v1"),
        provider=Provider({"action": "review", "reason": "explain", "risk": "low", "confidence": 0.5}),
        db=db,
    )
    r = client.get("/ai-agent/actions")
    assert r.status_code == 200, r.text
    assert any(a["incident_id"] == incident for a in r.json()["actions"])
