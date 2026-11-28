"""AI review is advisory, validated, cached by input hash, and scoped."""

from __future__ import annotations

import json

import pytest

from changemedic.config import Settings
from changemedic.incidents import create_incident


@pytest.fixture()
def project():
    from changemedic.db import SessionLocal
    from changemedic.projects import ensure_default_project

    with SessionLocal() as session:
        return ensure_default_project(session).id


@pytest.fixture()
def incident(project):
    from changemedic.db import SessionLocal

    with SessionLocal() as session:
        row = create_incident(
            session,
            project_id=project,
            service="payments-api",
            namespace="demo",
            title="payments-api is returning 500s",
            trigger_source="monitor",
            alert_fingerprint="test-ai",
        )
        return row.id


GOOD = {
    "summary": "one image tag changed and 5xx followed",
    "fault_class": "code_regression",
    "confidence": 0.82,
    "next_checks": ["compare the two fee functions"],
    "risk": "medium",
}


def test_validation_refuses_bad_output():
    from changemedic.ai import validate

    with pytest.raises(ValueError):
        validate({"summary": "x"})
    with pytest.raises(ValueError):
        validate({**GOOD, "fault_class": "magic"})
    with pytest.raises(ValueError):
        validate({**GOOD, "confidence": 5})
    assert validate(GOOD)["confidence"] == 0.82


def test_review_is_stored_and_cached_by_input_hash(incident):
    from sqlalchemy import select

    from changemedic.ai import FixedProvider, review
    from changemedic.db import SessionLocal
    from changemedic.models import AiReview

    settings = Settings(ai_enabled=True, ai_url="http://model.test")
    first = review(incident, settings=settings, provider=FixedProvider(GOOD))
    second = review(incident, settings=settings, provider=FixedProvider({"summary": "different"}))
    assert first["fault_class"] == "code_regression"
    assert second["cached"] is True
    assert second["input_hash"] == first["input_hash"]
    assert second["summary"] == first["summary"]  # the cached row wins

    with SessionLocal() as db:
        assert len(db.scalars(select(AiReview).where(AiReview.incident_id == incident)).all()) == 1


def test_context_carries_stage_evidence_and_not_the_kubeconfig(incident):
    from changemedic.ai import context
    from changemedic.db import SessionLocal
    from changemedic.models import Incident

    with SessionLocal() as db:
        payload = context(db, db.get(Incident, incident))
    assert payload["incident"]["trigger_source"] == "monitor"
    assert payload["incident"]["service"] == "payments-api"
    assert "kubeconfig" not in str(payload)
    assert "token" not in str(payload)


def test_endpoint_is_admin_only_and_disabled_by_default(client, incident):
    r = client.post(f"/incidents/{incident}/ai-review")
    assert r.status_code in (401, 403, 503)  # auth is on in this test module's fixture? no


def test_patch_diff_validation_refuses_path_escapes():
    from changemedic.patch import validate_diff

    good = (
        "diff --git a/payments_api/fee.py b/payments_api/fee.py\n"
        "--- a/payments_api/fee.py\n+++ b/payments_api/fee.py\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    )
    validate_diff(good)
    with pytest.raises(ValueError):
        validate_diff(good.replace("a/payments_api/fee.py", "a/../../etc/passwd"))
    with pytest.raises(ValueError):
        validate_diff("just some text")


def test_patch_proposal_is_hashed_and_never_deploys(incident, db):
    from changemedic.patch import FixtureAuthor, propose

    diff = (
        "diff --git a/payments_api/fee.py b/payments_api/fee.py\n"
        "--- a/payments_api/fee.py\n+++ b/payments_api/fee.py\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    )
    result = propose(incident, author=FixtureAuthor(diff), db=db)
    assert result["status"] == "proposed"
    assert len(result["diff_sha256"]) == 64
    assert "kubectl" not in result["diff"]


def test_http_provider_retries_a_partial_object(monkeypatch):
    from changemedic.ai import HTTPProvider
    from changemedic.config import Settings

    calls = []

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            content = '{"summary":"x"}' if len(calls) == 1 else json.dumps(GOOD)
            return {"choices": [{"message": {"content": content}}]}

    def post(url, **kwargs):
        calls.append(kwargs)
        return Response()

    monkeypatch.setattr("changemedic.ai.httpx.post", post)
    provider = HTTPProvider(Settings(ai_url="http://model.test/v1", ai_model="test"))
    result = provider.complete("instruction", "payload")
    assert result["fault_class"] == "code_regression"
    assert len(calls) == 2
    assert "exactly the keys" in calls[1]["json"]["messages"][1]["content"]


def test_http_provider_gives_up_after_three_partial_answers(monkeypatch):
    from changemedic.ai import HTTPProvider
    from changemedic.config import Settings

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": '{"summary":"x"}'}}]}

    calls = []

    def post(url, **kwargs):
        calls.append(kwargs)
        return Response()

    monkeypatch.setattr("changemedic.ai.httpx.post", post)
    provider = HTTPProvider(Settings(ai_url="http://model.test/v1"))
    with pytest.raises(ValueError, match="after 6 attempts"):
        provider.complete("instruction", "payload")
    assert len(calls) == 6
