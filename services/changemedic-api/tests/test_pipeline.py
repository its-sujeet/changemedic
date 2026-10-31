from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from changemedic.incidents import create_incident
from changemedic.pipeline import Snapshot, investigate


def pod(name: str, ready: bool, restarts: int, terminated: str = "", waiting: str = ""):
    state = SimpleNamespace(waiting=SimpleNamespace(reason=waiting) if waiting else None)
    last_state = SimpleNamespace(
        terminated=SimpleNamespace(reason=terminated, exit_code=137, finished_at=NOW)
        if terminated
        else None
    )
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, creation_timestamp=NOW),
        spec=SimpleNamespace(
            node_name="changemedic",
            containers=[
                SimpleNamespace(env=[SimpleNamespace(name="DB_URL", value="postgresql://u:p@db/x")])
            ],
        ),
        status=SimpleNamespace(
            phase="Running",
            conditions=[SimpleNamespace(type="Ready", status="True" if ready else "False")],
            container_statuses=[
                SimpleNamespace(
                    name="payments-api",
                    image="ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
                    image_id="sha256:abc",
                    restart_count=restarts,
                    state=state,
                    last_state=last_state,
                )
            ],
        ),
    )


NOW = datetime(2026, 10, 28, 10, 15, tzinfo=UTC)


def event(reason: str) -> SimpleNamespace:
    return SimpleNamespace(
        reason=reason,
        type="Warning",
        count=3,
        message=f"{reason} on pod",
        last_timestamp=NOW,
        involved_object=SimpleNamespace(kind="Pod", name="payments-api-abc"),
    )


def deployment(ready: int, progressing: str = "ProgressDeadlineExceeded"):
    return SimpleNamespace(
        metadata=SimpleNamespace(name="payments-api", generation=3),
        spec=SimpleNamespace(replicas=1),
        status=SimpleNamespace(
            observed_generation=3,
            updated_replicas=1,
            ready_replicas=ready,
            available_replicas=ready,
            conditions=[
                SimpleNamespace(
                    type="Progressing", status="False", reason=progressing, message="stalled"
                )
            ],
        ),
    )


@dataclass
class FakeCollector:
    snapshot: Snapshot
    calls: list[tuple[str, str, str]] = field(default_factory=list)

    def __call__(self, namespace: str, service: str, selector: str) -> Snapshot:
        self.calls.append((namespace, service, selector))
        return self.snapshot


def test_oom_investigation_produces_capsule_and_hypothesis(db):
    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=False, restarts=3, terminated="OOMKilled")],
            events=[event("BackOff")],
            deployments=[deployment(ready=0)],
            logs={"logs/payments-api-1-current.log": "startup out of memory\n"},
        )
    )
    incident = create_incident(
        db, service="payments-api", namespace="demo", title="pods down", trigger_source="test"
    )
    result = investigate(db, incident, collector=collector)

    assert result.status == "investigated"
    assert result.fault_class == "oom_killed"
    assert result.confidence and result.confidence >= 0.8
    assert result.capsule_path

    capsule_dir = Path(result.capsule_path)
    assert (capsule_dir / "capsule.json").exists()
    assert (capsule_dir / "summary.json").exists()
    assert (capsule_dir / "logs" / "payments-api-1-current.log").exists()

    import json

    payload = json.loads((capsule_dir / "capsule.json").read_text())
    assert payload["hypotheses"][0]["fault_class"] == "oom_killed"
    assert payload["reproduction"]["status"] == "not_attempted"

    from changemedic.collectors.capsule import Capsule

    ok, problems = Capsule(result.id, root=capsule_dir.parent).verify()
    assert ok, problems


def test_collector_failure_is_recorded_not_raised(db):
    def boom(namespace: str, service: str, selector: str) -> Snapshot:
        raise RuntimeError("apiserver unreachable")

    incident = create_incident(db, service="payments-api", namespace="demo", title="x")
    result = investigate(db, incident, collector=boom)

    assert result.status == "failed"
    detail = db.get(type(incident), incident.id)
    stage2 = next(s for s in detail.stages if s.stage == 2)
    assert stage2.status == "failed"
    assert "apiserver unreachable" in stage2.detail


def test_readiness_investigation_uses_deployment_state(db):
    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=False, restarts=0, waiting="")],
            events=[event("Unhealthy")],
            deployments=[deployment(ready=0)],
        )
    )
    incident = create_incident(db, service="payments-api", namespace="demo", title="no endpoints")
    result = investigate(db, incident, collector=collector)
    assert result.fault_class == "readiness_failure"


def test_capsule_records_deployment_delta(db):
    from changemedic.ledger import record_deployment
    from changemedic.schemas import DeployEvent

    good = {"resources": {"limits": {"memory": "256Mi"}}}
    bad = {"resources": {"limits": {"memory": "32Mi"}}}
    record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/acme/payments:1.0.0",
            helm_revision=7,
            commit_sha="aaa",
            values=good,
        ),
    )
    record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/acme/payments:1.0.0",
            helm_revision=8,
            commit_sha="bbb",
            values=bad,
        ),
    )

    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=False, restarts=2, terminated="OOMKilled")],
            events=[event("BackOff")],
            deployments=[deployment(ready=0)],
        )
    )
    incident = create_incident(db, service="payments-api", namespace="demo", title="oom")
    result = investigate(db, incident, collector=collector)

    import json

    payload = json.loads((Path(result.capsule_path) / "capsule.json").read_text())
    assert payload["change_set"]["resources_changed"] is True
    assert payload["change_set"]["changes"][0]["field"] == "resources.limits.memory"
    assert payload["deployments"]["last_good"]["helm_revision"] == 7
    assert payload["deployments"]["current"]["helm_revision"] == 8
    assert payload["hypotheses"][0]["fault_class"] == "oom_killed"


def test_code_regression_is_found_from_a_live_measurement(db):
    """The hypothesis a healthy-looking deployment hides: pods fine, traffic failing."""
    from changemedic.metrics import probe_reading

    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=True, restarts=0)],
            events=[],
            deployments=[deployment(ready=1, progressing="NewReplicaSetAvailable")],
            metrics=probe_reading(
                "demo",
                "payments-api",
                fetch=lambda: {
                    "total": 20,
                    "errors": 7,
                    "error_rate": 0.35,
                    "p95_ms": 9.1,
                    "mean_ms": 3.4,
                    "status_counts": {"200": 13, "500": 7},
                    "first_error_body": "total exceeds configured limit",
                },
            ),
        )
    )
    incident = create_incident(db, service="payments-api", namespace="demo", title="charges failing")
    result = investigate(db, incident, collector=collector)

    assert result.fault_class == "code_regression"
    assert result.confidence == 0.64  # no image change recorded in the ledger

    import json

    capsule_dir = Path(result.capsule_path)
    error_rate = json.loads((capsule_dir / "metrics" / "error_rate.json").read_text())
    assert error_rate["error_rate"] == 0.35
    assert error_rate["source"] == "probe"
    assert (capsule_dir / "metrics" / "p95_latency.json").exists()

    payload = json.loads((capsule_dir / "capsule.json").read_text())
    assert payload["metrics"]["error_rate"] == 0.35
    assert "metrics/error_rate.json" in payload["hypotheses"][0]["evidence"]

    from changemedic.collectors.capsule import Capsule

    ok, problems = Capsule(result.id, root=capsule_dir.parent).verify()
    assert ok, problems


def test_no_measurement_means_no_code_regression_hypothesis(db):
    """Silence is not evidence: without a reading the rule must not fire."""
    from changemedic.metrics import unavailable

    collector = FakeCollector(
        Snapshot(
            pods=[pod("payments-api-1", ready=True, restarts=0)],
            events=[],
            deployments=[deployment(ready=1, progressing="NewReplicaSetAvailable")],
            metrics=unavailable("Prometheus unreachable"),
        )
    )
    incident = create_incident(db, service="payments-api", namespace="demo", title="quiet")
    result = investigate(db, incident, collector=collector)

    assert result.fault_class is None
    stage4 = next(s for s in result.stages if s.stage == 4)
    assert stage4.status == "skipped"
