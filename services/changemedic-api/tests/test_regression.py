"""Stage 8's regression suite: parsing, execution and the roll-up verdict."""

from __future__ import annotations

import httpx
import pytest

from changemedic.regression import (
    Check,
    CheckError,
    parse_checks,
    parse_checks_text,
    run_checks,
    verdict,
)


def test_parse_accepts_a_bare_list_and_a_wrapper():
    assert [c.name for c in parse_checks([{"name": "a", "path": "/a"}])] == ["a"]
    assert [c.name for c in parse_checks({"checks": [{"path": "/b"}]})] == ["check-1"]
    assert parse_checks_text("") == []


def test_parse_rejects_a_document_it_cannot_replay():
    with pytest.raises(CheckError):
        parse_checks("not json")
    with pytest.raises(CheckError):
        parse_checks([{"name": "x", "path": "no-slash"}])
    with pytest.raises(CheckError):
        parse_checks([{"name": "x"}, {"name": "x"}])
    with pytest.raises(CheckError):
        parse_checks("42")


def test_run_checks_passes_and_fails_independently():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, text="ok")
        if request.url.path == "/charge":
            return httpx.Response(200, text="charged 1")
        return httpx.Response(503, text="down")

    checks = [
        Check(name="health", path="/healthz"),
        Check(name="charge", method="POST", path="/charge", body_contains="charged"),
        Check(name="broken", path="/missing"),
    ]
    results = run_checks(checks, "http://svc", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert [r["ok"] for r in results] == [True, True, False]
    assert "expected 200, got 503" in results[2]["detail"]


def test_verdict_wording():
    ok, detail = verdict([{"name": "a", "ok": True}, {"name": "b", "ok": True}])
    assert ok and detail == "2/2 regression checks passed"

    ok, detail = verdict([{"name": "a", "ok": True}, {"name": "b", "ok": False}])
    assert not ok and "failed: b" in detail

    ok, detail = verdict([], configured=0)
    assert not ok and detail == "no regression checks configured"


def test_project_regression_checks_round_trip(client):
    payload = {
        "service": "checkout",
        "namespace": "demo",
        "checks": [
            {"name": "health", "path": "/healthz"},
            {"name": "charge", "method": "POST", "path": "/charge", "expect_status": 201},
        ],
    }
    created = client.post("/projects", json=payload)
    assert created.status_code == 201, created.text
    slug = created.json()["id"]
    assert [c["name"] for c in created.json()["checks"]] == ["health", "charge"]

    patched = client.patch("/projects/" + slug, json={"checks_json": "[]"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["checks"] is None


def test_project_rejects_an_unusable_check(client):
    bad = client.post(
        "/projects",
        json={"service": "nope", "namespace": "demo", "checks": [{"path": "relative"}]},
    )
    assert bad.status_code == 422


def test_stage_eight_fails_when_the_suite_breaks_even_if_the_fault_is_gone(monkeypatch):
    """The two halves of stage 8 are separate claims, and both must hold."""
    from contextlib import contextmanager

    from changemedic import remediation
    from changemedic.regression import Check

    @contextmanager
    def fake_url(namespace, service, port=80, *, kubeconfig=""):
        yield "http://" + service

    monkeypatch.setattr("changemedic.reproduce.service_url", fake_url)
    monkeypatch.setattr(
        "changemedic.remediation.run_checks",
        lambda checks, base: [{"name": "charge", "ok": False, "detail": "expected 200, got 500"}],
    )
    plan = remediation.RemediationPlan(
        incident_id="inc-1",
        action="rollback_release",
        namespace="demo",
        service="checkout",
        release="checkout",
        target_revision=3,
        target_image="demo/checkout:1",
        manifest="kind: Deployment",
        reason="test",
        fault_class="code_regression",
        checks=(Check(name="charge", method="POST", path="/charge"),),
    )
    result = remediation.KubeExecutor()._finish(plan, True, "0% of 20 replayed requests fail")
    assert result.verified is False
    assert "0/1 regression checks passed" in result.detail
    assert result.checks[0]["name"] == "charge"


def test_stage_eight_without_checks_says_so(monkeypatch):
    from changemedic import remediation

    plan = remediation.RemediationPlan(
        incident_id="inc-2",
        action="rollback_release",
        namespace="demo",
        service="checkout",
        release="checkout",
        target_revision=3,
        target_image="demo/checkout:1",
        manifest="kind: Deployment",
        reason="test",
        fault_class="crashloop",
    )
    result = remediation.KubeExecutor()._finish(plan, True, "pods Ready")
    assert result.verified is True
    assert "no regression checks configured" in result.detail


def test_probe_body_string_is_parsed_as_json(client):
    """A probe body written as a JSON string must replay as that object."""
    created = client.post(
        "/projects",
        json={
            "service": "probe-body",
            "namespace": "demo",
            "probe": {"method": "POST", "path": "/charge", "body": '{"amount": 1}'},
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["probe"]["body"] == {"amount": 1}


def test_check_with_a_json_body_is_sent_as_json():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.read()
        seen["content_type"] = request.headers.get("content-type", "")
        return httpx.Response(200, text="charged")

    checks = [
        Check(name="charge", method="POST", path="/charge", body='{"amount": 1}',
              body_contains="charged")
    ]
    results = run_checks(
        checks, "http://svc", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert results[0]["ok"] is True
    import json as _json

    assert _json.loads(seen["body"]) == {"amount": 1}
    assert "application/json" in seen["content_type"]
