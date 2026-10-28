from __future__ import annotations

from pathlib import Path

import pytest

from changemedic.policies import PolicyError, load_policies, parse_policies

REPO_POLICIES = Path(__file__).resolve().parents[3] / "deploy" / "policies.yaml"


def test_repo_policy_file_loads_and_covers_every_fault_class():
    policies = load_policies(REPO_POLICIES)
    assert len(policies.policies) == 5
    for fault in (
        "image_pull",
        "crash_loop",
        "oom_killed",
        "readiness_failure",
        "code_regression",
    ):
        assert policies.for_fault(fault) is not None, fault
    assert policies.for_fault("image_pull").autonomy == "auto"
    assert policies.for_fault("oom_killed").constraints["max_memory"] == "512Mi"


def test_observe_mode_blocks_everything():
    policies = load_policies(REPO_POLICIES)
    decision = policies.decide("image_pull", "observe", "demo")
    assert decision.allowed is False
    assert decision.status == "blocked"
    assert "observe" in decision.reason


def test_assist_mode_runs_auto_and_asks_for_approve():
    policies = load_policies(REPO_POLICIES)

    auto = policies.decide("image_pull", "assist", "demo")
    assert auto.allowed is True
    assert auto.requires_approval is False
    assert auto.action == "revert_image"

    guarded = policies.decide("oom_killed", "assist", "demo")
    assert guarded.allowed is True
    assert guarded.requires_approval is True
    assert guarded.status == "awaiting_approval"
    assert guarded.action == "patch_resources"


def test_auto_mode_skips_approval():
    policies = load_policies(REPO_POLICIES)
    decision = policies.decide("code_regression", "auto", "demo")
    assert decision.allowed is True
    assert decision.requires_approval is False


def test_namespace_guardrail_blocks_other_namespaces():
    policies = load_policies(REPO_POLICIES)
    decision = policies.decide("image_pull", "auto", "production")
    assert decision.allowed is False
    assert "allowed_namespaces" in decision.reason


def test_unknown_fault_class_has_no_action():
    policies = load_policies(REPO_POLICIES)
    assert policies.decide("cosmic_ray", "auto", "demo").allowed is False
    assert policies.decide(None, "auto", "demo").allowed is False


def test_invalid_autonomy_is_rejected():
    with pytest.raises(PolicyError):
        parse_policies(
            {
                "policies": [
                    {"match": {"fault_class": "image_pull"}, "action": "revert_image", "autonomy": "yolo"}
                ]
            }
        )


def test_missing_required_keys_are_rejected():
    with pytest.raises(PolicyError):
        parse_policies({"policies": [{"match": {"fault_class": "image_pull"}, "autonomy": "auto"}]})


def test_missing_file_raises():
    with pytest.raises(PolicyError):
        load_policies(Path("/nonexistent/policies.yaml"))
