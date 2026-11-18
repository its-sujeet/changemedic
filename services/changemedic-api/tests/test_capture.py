"""Capturing the running manifest when the deploy report was thin."""

from __future__ import annotations

from types import SimpleNamespace

import yaml

from changemedic import capture, remediation


def deployment(image: str = "ghcr.io/acme/checkout:1.2.3", memory: str = "256Mi"):
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "checkout-api",
            "namespace": "demo",
            "labels": {"app.kubernetes.io/name": "checkout-api"},
            "resourceVersion": "12345",
            "uid": "abc",
            "managedFields": [{"manager": "helm"}],
        },
        "spec": {
            "selector": {"matchLabels": {"app.kubernetes.io/name": "checkout-api"}},
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": image,
                            "resources": {"limits": {"memory": memory}},
                        }
                    ]
                }
            },
        },
        "status": {"readyReplicas": 1},
    }


def test_capture_returns_clean_manifest_and_values():
    manifest, values = capture.capture([deployment()], "checkout-api")
    parsed = yaml.safe_load(manifest)
    assert parsed["kind"] == "Deployment"  # sanitize_for_serialization drops it
    assert parsed["apiVersion"] == "apps/v1"
    assert parsed["metadata"]["name"] == "checkout-api"
    assert "resourceVersion" not in parsed["metadata"]
    assert "managedFields" not in parsed["metadata"]
    assert "status" not in parsed
    assert values == {
        "image": {"repository": "ghcr.io/acme/checkout", "tag": "1.2.3"},
        "resources": {"limits": {"memory": "256Mi"}},
    }


def test_finder_matches_by_name_or_label():
    obj = deployment()
    obj["metadata"]["name"] = "something-else"
    assert capture.find_deployment([obj], "checkout-api") is not None
    assert capture.find_deployment([], "checkout-api") is None


def test_image_parts_handles_tags_and_digests():
    assert capture.image_parts("repo/app:1.0") == ("repo/app", "1.0")
    assert capture.image_parts("localhost:5000/app") == ("localhost:5000/app", "")
    assert capture.image_parts("app@sha256:dead") == ("app", "sha256:dead")


def test_capture_keeps_supplied_values_when_present():
    _, values = capture.capture([deployment()], "checkout-api", values={"failRate": "1"})
    assert values == {"failRate": "1"}


def _plan(action: str):
    decision = SimpleNamespace(allowed=True, reason="allowed", requires_approval=False)
    policy = SimpleNamespace(action=action, constraints={})
    current = SimpleNamespace(
        namespace="demo", image_repo="ghcr.io/acme/checkout", image_tag="2.0.0"
    )
    last_good = SimpleNamespace(
        manifest_yaml="",
        helm_revision=3,
        values_json="{}",
        image_repo="ghcr.io/acme/checkout",
        image_tag="1.0.0",
    )
    return dict(
        incident=SimpleNamespace(id="inc-1", service="checkout-api", fault_class="crash_loop"),
        decision=decision,
        policy=policy,
        current=current,
        last_good=last_good,
    )


def test_rollback_is_allowed_without_a_captured_manifest_when_helm_can_do_it(monkeypatch):
    monkeypatch.setattr("changemedic.remediation.shutil.which", lambda name: "/usr/bin/helm")
    plan = remediation.plan_remediation(**_plan("rollback_release"))
    assert plan.action == "rollback_release"
    assert plan.target_revision == 3


def test_other_actions_still_need_the_manifest(monkeypatch):
    monkeypatch.setattr("changemedic.remediation.shutil.which", lambda name: "/usr/bin/helm")
    try:
        remediation.plan_remediation(**_plan("revert_image"))
    except remediation.RemediationBlocked as exc:
        assert "no captured manifest" in str(exc)
    else:  # pragma: no cover - the assertion above is the test
        raise AssertionError("revert_image must not proceed without a captured manifest")
