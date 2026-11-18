from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from changemedic.config import Settings
from changemedic.incidents import create_incident
from changemedic.pipeline import Snapshot, investigate, remediate
from changemedic.policies import parse_policies
from changemedic.remediation import (
    ActionResult,
    RemediationBlocked,
    RemediationPlan,
    VerificationResult,
    parse_quantity,
    plan_remediation,
)

MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: payments-api
  namespace: demo
spec:
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: payments-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: payments-api
    spec:
      containers:
        - name: payments-api
          image: ghcr.io/acme/payments:1.0.0
          resources:
            limits:
              memory: 256Mi
"""

GOOD_VALUES = {"image": {"repository": "ghcr.io/acme/payments", "tag": "1.0.0"},
               "resources": {"limits": {"memory": "256Mi"}}}

POLICIES = parse_policies(
    yaml.safe_load(
        """
guardrails:
  allowed_namespaces: ["demo"]
  require_verification: true
policies:
  - match: { fault_class: image_pull }
    action: revert_image
    autonomy: auto
  - match: { fault_class: oom_killed }
    action: patch_resources
    autonomy: approve
    constraints: { max_memory: 512Mi }
  - match: { fault_class: crash_loop }
    action: rollback_release
    autonomy: approve
  - match: { fault_class: readiness_failure }
    action: delete_pod
    autonomy: approve
"""
    )
)

CURRENT = SimpleNamespace(namespace="demo", manifest_yaml=MANIFEST, image_repo="ghcr.io/acme/payments",
                          image_tag="1.1.0", helm_revision=14)
LAST_GOOD = SimpleNamespace(
    namespace="demo",
    manifest_yaml=MANIFEST,
    image_repo="ghcr.io/acme/payments",
    image_tag="1.0.0",
    helm_revision=13,
    values_json=json.dumps(GOOD_VALUES),
)


def incident(fault_class="oom_killed", id="inc-20261030-195614-e1aa"):
    return SimpleNamespace(id=id, service="payments-api", namespace="demo", fault_class=fault_class)


# -- planning -----------------------------------------------------------------


def test_plan_translates_the_policy_action():
    decision = POLICIES.decide("oom_killed", "assist", "demo")
    plan = plan_remediation(
        incident=incident(),
        decision=decision,
        policy=POLICIES.for_fault("oom_killed"),
        current=CURRENT,
        last_good=LAST_GOOD,
        settings=Settings(),
    )
    assert plan.action == "patch_resources"
    assert plan.resource_limits == {"memory": "256Mi"}
    assert plan.target_revision == 13
    assert plan.target_image == "ghcr.io/acme/payments:1.0.0"


def test_plan_refuses_in_observe_mode():
    decision = POLICIES.decide("oom_killed", "observe", "demo")
    with pytest.raises(RemediationBlocked) as exc:
        plan_remediation(
            incident=incident(), decision=decision, policy=POLICIES.for_fault("oom_killed"),
            current=CURRENT, last_good=LAST_GOOD, settings=Settings(),
        )
    assert "observe" in str(exc.value)


def test_plan_refuses_an_action_without_an_executor():
    decision = POLICIES.decide("readiness_failure", "auto", "demo")
    with pytest.raises(RemediationBlocked) as exc:
        plan_remediation(
            incident=incident("readiness_failure"), decision=decision,
            policy=POLICIES.for_fault("readiness_failure"), current=CURRENT,
            last_good=LAST_GOOD, settings=Settings(),
        )
    assert "no executor" in str(exc.value)


def test_plan_refuses_when_the_last_good_manifest_is_missing():
    decision = POLICIES.decide("crash_loop", "auto", "demo")
    with pytest.raises(RemediationBlocked) as exc:
        plan_remediation(
            incident=incident("crash_loop"), decision=decision,
            policy=POLICIES.for_fault("crash_loop"), current=CURRENT,
            last_good=SimpleNamespace(namespace="demo", manifest_yaml="", image_repo="", image_tag=""),
            settings=Settings(),
        )
    assert "no captured manifest" in str(exc.value)


def test_resource_restore_is_bounded_by_the_policy_ceiling():
    policy = parse_policies(
        {
            "policies": [
                {
                    "match": {"fault_class": "oom_killed"},
                    "action": "patch_resources",
                    "autonomy": "auto",
                    "constraints": {"max_memory": "128Mi"},
                }
            ]
        }
    ).for_fault("oom_killed")
    decision = SimpleNamespace(allowed=True, reason="mode=auto")
    with pytest.raises(RemediationBlocked) as exc:
        plan_remediation(
            incident=incident(), decision=decision, policy=policy, current=CURRENT,
            last_good=LAST_GOOD, settings=Settings(),
        )
    assert "ceiling" in str(exc.value)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("256Mi", 256 * 1024**2), ("1Gi", 1024**3), ("512974592", 512974592), ("bogus", None)],
)
def test_quantity_parsing(text, expected):
    assert parse_quantity(text) == expected


# -- autonomy ladder ----------------------------------------------------------


def test_ladder_assist_requires_approval_for_approve_policies():
    decision = POLICIES.decide("crash_loop", "assist", "demo")
    assert decision.allowed
    assert decision.requires_approval
    assert decision.status == "awaiting_approval"


def test_ladder_assist_runs_auto_policies():
    decision = POLICIES.decide("image_pull", "assist", "demo")
    assert decision.allowed
    assert not decision.requires_approval


def test_ladder_auto_runs_everything():
    decision = POLICIES.decide("crash_loop", "auto", "demo")
    assert decision.allowed
    assert not decision.requires_approval


def test_ladder_refuses_outside_guardrails():
    decision = POLICIES.decide("crash_loop", "auto", "production")
    assert not decision.allowed
    assert "guardrails" in decision.reason


# -- stages 7 and 8 -----------------------------------------------------------


class FakeExecutor:
    def __init__(self, *, verified: bool = True) -> None:
        self.verified = verified
        self.applied: list = []
        self.verified_plans: list = []

    def apply(self, plan):
        self.applied.append(plan)
        return ActionResult("applied", plan.action, "done", method="fake")

    def verify(self, plan, **kwargs):
        self.verified_plans.append(plan)
        return VerificationResult(
            verified=self.verified,
            detail="pods Ready" if self.verified else "fault still observable",
        )


def _incident_at_stage6(db, fault_class="oom_killed"):
    from changemedic.ledger import record_deployment
    from changemedic.schemas import DeployEvent
    from tests.test_pipeline import FakeCollector, deployment, event, pod

    record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/acme/payments:1.0.0",
            helm_revision=13,
            values=GOOD_VALUES,
            manifest=MANIFEST,
        ),
    )
    record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/acme/payments:1.1.0",
            helm_revision=14,
            values=GOOD_VALUES,
            manifest=MANIFEST,
        ),
    )
    row = create_incident(db, service="payments-api", namespace="demo", title="incident")
    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=False, restarts=3, terminated="OOMKilled")],
            events=[event("BackOff")],
            deployments=[deployment(ready=0)],
        )
    )
    investigated = investigate(db, row, collector=collector)
    investigated.fault_class = fault_class
    db.commit()
    return investigated


def test_approve_policy_proposes_and_waits(db, monkeypatch):
    monkeypatch.setattr("changemedic.pipeline.get_settings", lambda: Settings(mode="assist"))
    incident = _incident_at_stage6(db)
    executor = FakeExecutor()

    result = remediate(db, incident, executor=executor)  # type: ignore[arg-type]

    assert result.status == "awaiting_approval"
    assert executor.applied == []
    stage7 = next(s for s in result.stages if s.stage == 7)
    assert stage7.status == "pending"
    assert "patch_resources" in stage7.detail
    proposal = json.loads((Path(result.capsule_path) / "remediation.json").read_text())
    assert proposal["plan"]["action"] == "patch_resources"
    assert "action" not in proposal


def test_approved_remediation_applies_and_verifies(db, monkeypatch):
    monkeypatch.setattr("changemedic.pipeline.get_settings", lambda: Settings(mode="assist"))
    incident = _incident_at_stage6(db)
    executor = FakeExecutor()

    result = remediate(db, incident, executor=executor, approved=True)  # type: ignore[arg-type]

    assert result.status == "resolved"
    assert result.verified is True
    assert executor.applied[0].action == "patch_resources"
    assert executor.verified_plans[0].action == "patch_resources"

    stage7 = next(s for s in result.stages if s.stage == 7)
    stage8 = next(s for s in result.stages if s.stage == 8)
    assert stage7.status == "done"
    assert stage8.status == "done"

    capsule_dir = Path(result.capsule_path)
    payload = json.loads((capsule_dir / "capsule.json").read_text())
    assert payload["verification"]["verified"] is True
    assert payload["verification"]["artifact"] == "remediation.json"

    from changemedic.collectors.capsule import Capsule

    ok, problems = Capsule(result.id, root=capsule_dir.parent).verify()
    assert ok, problems


def test_failed_verification_is_not_a_fix(db, monkeypatch):
    monkeypatch.setattr("changemedic.pipeline.get_settings", lambda: Settings(mode="auto"))
    incident = _incident_at_stage6(db)
    executor = FakeExecutor(verified=False)

    result = remediate(db, incident, executor=executor, approved=True)  # type: ignore[arg-type]

    assert result.status == "verification_failed"
    assert result.verified is False
    stage8 = next(s for s in result.stages if s.stage == 8)
    assert stage8.status == "failed"
    payload = json.loads((Path(result.capsule_path) / "capsule.json").read_text())
    assert payload["verification"]["verified"] is False


def test_auto_mode_acts_without_approval(db, monkeypatch):
    monkeypatch.setattr("changemedic.pipeline.get_settings", lambda: Settings(mode="auto"))
    incident = _incident_at_stage6(db)
    executor = FakeExecutor()

    result = remediate(db, incident, executor=executor)  # type: ignore[arg-type]

    assert executor.applied, "mode=auto should not wait for a human"
    assert result.status == "resolved"


def test_observe_mode_never_acts(db, monkeypatch):
    monkeypatch.setattr("changemedic.pipeline.get_settings", lambda: Settings(mode="observe"))
    incident = _incident_at_stage6(db)
    executor = FakeExecutor()

    result = remediate(db, incident, executor=executor, approved=True)  # type: ignore[arg-type]

    assert executor.applied == []
    stage7 = next(s for s in result.stages if s.stage == 7)
    assert stage7.status == "skipped"
    assert "observe" in stage7.detail


def test_remediation_row_becomes_the_new_baseline(db, monkeypatch):
    """The next incident must diff against the restored values, not an empty doc."""
    from changemedic.ledger import deployment_values, last_good_deployment, latest_deployment

    monkeypatch.setattr("changemedic.pipeline.get_settings", lambda: Settings(mode="auto"))
    incident = _incident_at_stage6(db)
    remediate(db, incident, executor=FakeExecutor(), approved=True)  # type: ignore[arg-type]

    current = latest_deployment(db, "payments-api", "demo")
    assert current.deployed_by == "changemedic/fake"
    assert deployment_values(current)["resources"]["limits"]["memory"] == "256Mi"
    assert current.manifest_yaml

    good = last_good_deployment(db, "payments-api", "demo")
    assert good is not None
    assert good.status != "failed"


# -- traffic faults need a traffic measurement -------------------------------


def test_traffic_verdict_rejects_a_still_failing_service():
    from changemedic.remediation import traffic_verdict

    ok, detail = traffic_verdict(
        "code_regression",
        {"source": "probe", "error_rate": 1.0, "requests": 20},
    )
    assert ok is False
    assert "fault still observable" in detail
    assert "100%" in detail


def test_traffic_verdict_accepts_a_clean_measurement():
    from changemedic.remediation import traffic_verdict

    ok, detail = traffic_verdict(
        "code_regression",
        {"source": "probe", "error_rate": 0.0, "requests": 20},
    )
    assert ok is True
    assert "0%" in detail


def test_traffic_verdict_refuses_to_certify_without_a_measurement():
    """A traffic fault verified from readiness would be circular: readiness was true."""
    from changemedic.remediation import traffic_verdict

    ok, detail = traffic_verdict(
        "code_regression",
        {"source": "unavailable", "error_rate": None, "detail": "only 0/1 pod(s) Ready"},
    )
    assert ok is False
    assert "cannot be verified from pod state" in detail
    assert "only 0/1 pod(s) Ready" in detail


def test_plan_records_the_fault_class_it_is_supposed_to_remove():
    incident = SimpleNamespace(
        id="inc-1",
        fault_class="crash_loop",
        service="payments-api",
        namespace="demo",
        severity="critical",
    )
    current = SimpleNamespace(
        namespace="demo", manifest_yaml=MANIFEST, image_repo="ghcr.io/acme/payments",
        image_tag="1.1.0", image_digest="", values=json.dumps(GOOD_VALUES),
    )
    last_good = SimpleNamespace(
        namespace="demo", manifest_yaml=MANIFEST, image_repo="ghcr.io/acme/payments",
        image_tag="1.0.0", image_digest="", values=json.dumps(GOOD_VALUES),
    )
    decision = SimpleNamespace(allowed=True, requires_approval=True, reason="approve", load_path=())

    plan = plan_remediation(
        incident=incident,
        decision=decision,
        policy=POLICIES.for_fault("crash_loop"),
        current=current,
        last_good=last_good,
        settings=Settings(),
    )
    assert plan.fault_class == "crash_loop"
    assert plan.as_dict()["fault_class"] == "crash_loop"


def test_verification_measurement_is_kept_in_the_capsule(tmp_path):
    from changemedic.collectors.capsule import build_capsule
    from changemedic.remediation import record_remediation

    capsule = build_capsule(
        incident_id="inc-tv-1",
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={"source": "manual"},
        root=tmp_path,
    )
    plan = RemediationPlan(
        incident_id="inc-tv-1",
        action="rollback_release",
        namespace="demo",
        service="payments-api",
        release="payments-api",
        target_revision=22,
        target_image="ghcr.io/acme/payments:1.0.0",
        manifest=MANIFEST,
        reason="policy autonomy=approve",
        fault_class="code_regression",
    )
    record_remediation(
        capsule,
        plan,
        ActionResult("applied", "rollback_release", "helm rollback -> 22", "helm"),
        VerificationResult(
            verified=True,
            detail="pods Ready and 0% of 20 replayed request(s) fail",
            replay={"source": "probe", "error_rate": 0.0, "requests": 20},
        ),
    )

    payload = json.loads((Path(capsule.root) / "verify" / "metrics.json").read_text())
    assert payload["error_rate"] == 0.0

    verification = json.loads((Path(capsule.root) / "capsule.json").read_text())["verification"]
    assert verification["verified"] is True
    ok, problems = capsule.verify()
    assert ok, problems


def test_capsule_summarises_the_remediation_without_opening_the_artifact(tmp_path):
    from changemedic.collectors.capsule import build_capsule
    from changemedic.remediation import record_remediation

    capsule = build_capsule(
        incident_id="inc-tv-2",
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={"source": "manual"},
        root=tmp_path,
    )
    plan = RemediationPlan(
        incident_id="inc-tv-2",
        action="revert_image",
        namespace="demo",
        service="payments-api",
        release="payments-api",
        target_revision=27,
        target_image="ghcr.io/acme/payments:1.0.0",
        manifest=MANIFEST,
        reason="policy autonomy=auto",
        fault_class="image_pull",
    )
    record_remediation(
        capsule,
        plan,
        ActionResult("applied", "revert_image", "helm rollback -> 27", "helm"),
        VerificationResult(verified=True, detail="pods Ready"),
    )

    summary = json.loads((Path(capsule.root) / "capsule.json").read_text())["remediation"]
    assert summary["action"] == "revert_image"
    assert summary["fault_class"] == "image_pull"
    assert summary["reason"] == "policy autonomy=auto"
    assert summary["method"] == "helm"
    assert summary["verified"] is True
    assert summary["artifact"] == "remediation.json"
    ok, problems = capsule.verify()
    assert ok, problems


def test_helm_failure_falls_back_to_the_last_good_manifest(monkeypatch):
    """A ServiceAccount that may patch the Deployment but not helm's release Secret.

    This is what the in-cluster install looked like before the operator Role got
    `update` on secrets: helm computed the target revision and then died on the
    release record. The fix must still land, and the recorded detail must name
    helm's real error instead of its kubeconfig warning.
    """
    import subprocess as sp

    from changemedic import remediation as rem

    def fake_run(cmd, **_kwargs):
        if "status" in cmd:
            return sp.CompletedProcess(cmd, 0, "{}", "")
        return sp.CompletedProcess(
            cmd,
            1,
            "",
            "WARNING: Kubernetes configuration file is group-readable. This is insecure. "
            "Location: /tmp/kubeconfig\n"
            "WARNING: Kubernetes configuration file is world-readable. This is insecure.\n"
            'Error: update: failed to update: secrets "sh.helm.release.v1.payments-api.v9" '
            'is forbidden: User "system:serviceaccount:changemedic:changemedic" cannot '
            'update resource "secrets"',
        )

    monkeypatch.setattr(rem.subprocess, "run", fake_run)
    monkeypatch.setattr(rem.shutil, "which", lambda _name: "/usr/local/bin/helm")
    monkeypatch.setattr(rem, "_clients", lambda kubeconfig="": (object(), object()))
    monkeypatch.setattr(
        rem, "_apply_documents", lambda core, docs, namespace: ["Deployment/payments-api"]
    )

    plan = RemediationPlan(
        incident_id="inc-helm-1",
        action="rollback_release",
        namespace="demo",
        service="payments-api",
        release="payments-api",
        target_revision=22,
        target_image="ghcr.io/acme/payments:1.0.0",
        manifest=MANIFEST,
        reason="policy autonomy=approve",
        fault_class="code_regression",
    )

    result = rem.KubeExecutor().apply(plan)

    assert result.status == "applied"
    assert result.method == "api-apply"
    assert result.detail.startswith("helm rollback failed: Error: update: failed to update")
    assert "WARNING" not in result.detail
    assert "last-good manifest" in result.detail
    assert result.evidence["helm"].startswith("helm rollback failed")


def test_traffic_verdict_describes_a_prometheus_measurement_without_a_request_count():
    """PromQL reports a rate over a window; there is no "20 replayed requests".

    The message used to read "0% of None replayed request(s) fail", which is a
    formatting bug that makes a correct fix look like a broken measurement.
    """
    from changemedic.remediation import traffic_verdict

    ok, detail = traffic_verdict(
        "code_regression",
        {"source": "prometheus", "error_rate": 0.03, "requests": None, "window_seconds": 60},
    )
    assert ok is True
    assert "None" not in detail
    assert "last 60s" in detail
    assert "prometheus" in detail
