from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from changemedic.config import Settings
from changemedic.incidents import create_incident
from changemedic.pipeline import Snapshot, investigate, reproduce
from changemedic.projects import DEMO_PROBE, parse_probe
from changemedic.reproduce import (
    ReproductionBlocked,
    ReproductionResult,
    _rewrite_namespace,
    observed_fault_class,
    plan_reproduction,
    record_reproduction,
    reproduction_namespace,
)

MANIFEST = """\
---
apiVersion: v1
kind: Service
metadata:
  name: payments-api
  namespace: demo
  labels:
    app.kubernetes.io/name: payments-api
    app.kubernetes.io/managed-by: Helm
  annotations:
    meta.helm.sh/release-name: payments-api
spec:
  ports:
    - port: 80
      targetPort: 8000
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: payments-api
  namespace: demo
  annotations:
    deployment.kubernetes.io/revision: "2"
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
          image: ghcr.io/its-sujeet/changemedic-payments-api:1.0.0
          resources:
            limits:
              memory: 32Mi
---
apiVersion: v1
kind: Namespace
metadata:
  name: demo
"""

ROW = SimpleNamespace(
    namespace="demo",
    manifest_yaml=MANIFEST,
    helm_revision=12,
    image_tag="1.0.0",
    image_digest="",
)


def incident(**kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", "inc-20261030-195120-d66b"),
        service="payments-api",
        namespace="demo",
        fault_class=kwargs.get("fault_class", "oom_killed"),
    )


# -- planning -----------------------------------------------------------------


def test_namespace_is_bounded_and_prefixed():
    ns = reproduction_namespace("inc-20261030-195120-d66b", Settings(repro_namespace_prefix="cm-repro-"))
    assert ns == "cm-repro-20261030-195120-d66b"
    assert len(ns) <= 63


def test_plan_uses_captured_manifest_and_expected_class():
    plan = plan_reproduction(incident=incident(), current=ROW, settings=Settings())
    assert plan.expected_fault_class == "oom_killed"
    assert plan.namespace == "cm-repro-20261030-195120-d66b"
    assert plan.source_namespace == "demo"
    assert plan.replay is None
    assert {d["kind"] for d in plan.documents()} == {"Service", "Deployment"}


def test_plan_blocked_without_a_captured_manifest():
    with pytest.raises(ReproductionBlocked) as exc:
        plan_reproduction(
            incident=incident(), current=SimpleNamespace(namespace="demo", manifest_yaml=""),
            settings=Settings(),
        )
    assert "no manifest captured" in str(exc.value)


def test_plan_blocked_without_a_fault_class():
    with pytest.raises(ReproductionBlocked) as exc:
        plan_reproduction(incident=incident(fault_class=None), current=ROW, settings=Settings())
    assert "no fault class" in str(exc.value)


def test_plan_blocked_in_observe_mode():
    with pytest.raises(ReproductionBlocked) as exc:
        plan_reproduction(
            incident=incident(), current=ROW, settings=Settings(mode="observe")
        )
    assert "observe" in str(exc.value)


def test_plan_blocked_outside_allowed_namespaces():
    with pytest.raises(ReproductionBlocked) as exc:
        plan_reproduction(
            incident=incident(),
            current=SimpleNamespace(namespace="prod", manifest_yaml=MANIFEST),
            settings=Settings(guard_allowed_namespaces="demo"),
        )
    assert "outside the allowed set" in str(exc.value)


def test_plan_asks_for_replay_only_for_code_regressions():
    plan = plan_reproduction(
        incident=incident(fault_class="code_regression"),
        current=ROW,
        settings=Settings(),
        probe=parse_probe(DEMO_PROBE),
    )
    assert plan.replay is not None
    # The replay is the project's probe, not a hard-coded endpoint: stage 2, 6
    # and 8 must send the same request or "fixed" is not comparable to "broken".
    assert plan.replay["method"] == "POST"
    assert plan.replay["path"] == "/charge"
    assert plan.replay["body"] == {"amount": 5000}
    assert plan.replay["requests"] == 20


def test_a_traffic_fault_is_blocked_without_a_probe():
    """No probe means no way to see the fault, so reproduction says so."""
    with pytest.raises(ReproductionBlocked) as exc:
        plan_reproduction(
            incident=incident(fault_class="code_regression"),
            current=ROW,
            settings=Settings(),
        )
    assert "no probe configured" in str(exc.value)


# -- manifest rewriting -------------------------------------------------------


def test_rewrite_moves_objects_and_drops_cluster_scoped_kinds():
    docs = _rewrite_namespace(MANIFEST, "cm-repro-abc")
    kinds = {d["kind"] for d in docs}
    assert "Namespace" not in kinds
    assert all(d["metadata"]["namespace"] == "cm-repro-abc" for d in docs)

    deployment = next(d for d in docs if d["kind"] == "Deployment")
    assert "deployment.kubernetes.io/revision" not in deployment["metadata"]["annotations"]
    assert deployment["metadata"]["labels"]["changemedic.io/reproduction"] == "true"
    assert "app.kubernetes.io/managed-by" not in deployment["metadata"]["labels"]
    service = next(d for d in docs if d["kind"] == "Service")
    assert "meta.helm.sh/release-name" not in service["metadata"]["annotations"]


# -- signature ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        ({"waiting_reasons": ["ImagePullBackOff"]}, "image_pull"),
        ({"terminated_reasons": ["OOMKilled"], "pods_total": 1}, "oom_killed"),
        ({"waiting_reasons": ["CrashLoopBackOff"], "pods_total": 1}, "crash_loop"),
        ({"pods_total": 1, "pods_ready": 0}, "readiness_failure"),
        ({"pods_total": 1, "pods_ready": 1}, "healthy"),
        ({}, None),
    ],
)
def test_observed_fault_class_matches_correlator_precedence(summary, expected):
    assert observed_fault_class(summary) == expected


# -- stage 6 through the pipeline ---------------------------------------------


class FakeRunner:
    def __init__(self, result: ReproductionResult) -> None:
        self.result = result
        self.plans: list = []

    def run(self, plan):
        self.plans.append(plan)
        self.result.namespace = plan.namespace
        self.result.finished_at = datetime.now(UTC)
        return self.result


def _investigated_incident(db):
    from changemedic.ledger import record_deployment
    from changemedic.schemas import DeployEvent
    from tests.test_pipeline import FakeCollector, deployment, event, pod

    record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
            helm_revision=12,
            values={"resources": {"limits": {"memory": "32Mi"}}},
            manifest=MANIFEST,
        ),
    )
    incident = create_incident(db, service="payments-api", namespace="demo", title="oom")
    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=False, restarts=3, terminated="OOMKilled")],
            events=[event("BackOff")],
            deployments=[deployment(ready=0)],
        )
    )
    return investigate(db, incident, collector=collector)


def test_confirmed_reproduction_updates_stage_and_capsule(db):
    incident = _investigated_incident(db)
    assert incident.fault_class == "oom_killed"

    runner = FakeRunner(
        ReproductionResult(
            status="confirmed",
            expected_fault_class="oom_killed",
            observed_fault_class="oom_killed",
            detail="oom_killed reproduced in cm-repro-20261030-195120-d66b",
        )
    )
    result = reproduce(db, incident, runner=runner)

    assert result.status == "reproduced"
    assert runner.plans[0].namespace == reproduction_namespace(result.id)
    stage6 = next(s for s in result.stages if s.stage == 6)
    assert stage6.status == "done"
    assert "reproduced" in stage6.detail

    capsule_dir = Path(result.capsule_path)
    reproduction = json.loads((capsule_dir / "reproduction.json").read_text())
    assert reproduction["confirmed"] is True
    assert reproduction["expected_fault_class"] == "oom_killed"

    capsule = json.loads((capsule_dir / "capsule.json").read_text())
    assert capsule["reproduction"]["status"] == "confirmed"
    assert capsule["reproduction"]["artifact"] == "reproduction.json"

    from changemedic.collectors.capsule import Capsule

    ok, problems = Capsule(result.id, root=capsule_dir.parent).verify()
    assert ok, problems


def test_unconfirmed_reproduction_is_recorded_as_failure(db):
    incident = _investigated_incident(db)
    runner = FakeRunner(
        ReproductionResult(
            status="not_reproduced",
            expected_fault_class="oom_killed",
            observed_fault_class="healthy",
            detail="revision stayed healthy",
        )
    )
    result = reproduce(db, incident, runner=runner)

    assert result.status == "investigated"
    stage6 = next(s for s in result.stages if s.stage == 6)
    assert stage6.status == "failed"
    assert "stayed healthy" in stage6.detail


def test_reproduction_without_manifest_skips_with_a_reason(db):
    from changemedic.ledger import record_deployment
    from changemedic.schemas import DeployEvent

    record_deployment(
        db,
        DeployEvent(image="ghcr.io/its-sujeet/changemedic-payments-api:1.0.0", helm_revision=3),
    )
    incident = create_incident(db, service="payments-api", namespace="demo", title="manual")
    incident.fault_class = "oom_killed"
    db.commit()

    result = reproduce(db, incident, runner=FakeRunner(ReproductionResult("error", None)))
    stage6 = next(s for s in result.stages if s.stage == 6)
    assert stage6.status == "skipped"
    assert "no manifest captured" in stage6.detail
    # nothing is claimed as verified
    assert result.status != "reproduced"


def test_capsule_reproduction_block_round_trips(tmp_path):
    from changemedic.collectors.capsule import Capsule, build_capsule

    capsule = build_capsule(
        incident_id="inc-test-1",
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={},
        root=tmp_path,
    )
    record_reproduction(
        capsule,
        ReproductionResult(
            status="confirmed",
            expected_fault_class="oom_killed",
            observed_fault_class="oom_killed",
            namespace="cm-repro-test-1",
            detail="ok",
        ),
    )
    ok, problems = Capsule("inc-test-1", root=tmp_path).verify()
    assert ok, problems
    payload = json.loads((tmp_path / "inc-test-1" / "capsule.json").read_text())
    assert payload["reproduction"]["namespace"] == "cm-repro-test-1"


# -- settlement ---------------------------------------------------------------


def test_startup_not_ready_is_not_a_verdict():
    """A fresh pod is NotReady; that is a rollout, not a readiness failure."""
    from changemedic.reproduce import settled_fault

    assert settled_fault("readiness_failure", streak=2, elapsed=3, settle_seconds=15) is False
    assert settled_fault("readiness_failure", streak=3, elapsed=9, settle_seconds=15) is False
    assert settled_fault("readiness_failure", streak=4, elapsed=16, settle_seconds=15) is True


def test_a_single_observation_is_never_enough():
    from changemedic.reproduce import settled_fault

    assert settled_fault("oom_killed", streak=1, elapsed=60, settle_seconds=15) is False
    assert settled_fault("oom_killed", streak=2, elapsed=60, settle_seconds=15) is True
    assert settled_fault(None, streak=5, elapsed=60, settle_seconds=15) is False


def test_settle_window_outlives_the_default_readiness_probe():
    from changemedic.config import Settings

    # chart defaults: initialDelaySeconds 2 + periodSeconds 5 x failureThreshold 2
    assert Settings().repro_settle_seconds >= 12
