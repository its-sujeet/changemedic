from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from changemedic.collectors.k8s import (
    deployment_state,
    event_digest,
    pod_env,
    pod_inventory,
    summarise,
)

NOW = datetime(2026, 10, 28, 10, 15, tzinfo=UTC)


@dataclass
class Meta:
    name: str = "payments-api-6b6594db96-abcde"
    creation_timestamp: datetime = NOW
    generation: int = 3


@dataclass
class State:
    waiting: Any = None


@dataclass
class Terminated:
    reason: str = "OOMKilled"
    exit_code: int = 137
    finished_at: datetime = NOW


@dataclass
class LastState:
    terminated: Terminated | None = None


@dataclass
class ContainerStatus:
    name: str = "payments-api"
    image: str = "ghcr.io/its-sujeet/changemedic-payments-api:1.0.0"
    image_id: str = "sha256:abc"
    restart_count: int = 0
    state: State = field(default_factory=State)
    last_state: LastState = field(default_factory=LastState)


@dataclass
class Condition:
    type: str
    status: str
    reason: str = ""
    message: str = ""


@dataclass
class PodStatus:
    phase: str = "Running"
    conditions: list[Condition] = field(default_factory=list)
    container_statuses: list[ContainerStatus] = field(default_factory=list)


@dataclass
class ContainerSpec:
    env: list[Any] = field(default_factory=list)


@dataclass
class PodSpec:
    node_name: str = "changemedic"
    containers: list[ContainerSpec] = field(default_factory=list)


@dataclass
class Pod:
    metadata: Meta = field(default_factory=Meta)
    status: PodStatus = field(default_factory=PodStatus)
    spec: PodSpec = field(default_factory=PodSpec)


@dataclass
class EnvVar:
    name: str
    value: str | None = None


def make_pod(**overrides: Any) -> Pod:
    pod = Pod()
    for key, value in overrides.items():
        setattr(pod, key, value)
    return pod


def test_pod_inventory_reports_oomkilled():
    pod = make_pod(
        status=PodStatus(
            phase="Running",
            conditions=[Condition("Ready", "False")],
            container_statuses=[
                ContainerStatus(
                    restart_count=4,
                    last_state=LastState(terminated=Terminated()),
                )
            ],
        )
    )
    [row] = pod_inventory([pod])
    assert row["ready"] is False
    assert row["restarts"] == 4
    assert row["last_terminated_reason"] == "OOMKilled"
    assert row["last_exit_code"] == 137


def test_pod_inventory_reports_image_pull_waiting_reason():
    pod = make_pod(
        status=PodStatus(
            phase="Pending",
            conditions=[Condition("Ready", "False")],
            container_statuses=[ContainerStatus(state=State(waiting=_Waiting("ImagePullBackOff")))],
        )
    )
    [row] = pod_inventory([pod])
    assert row["waiting_reason"] == "ImagePullBackOff"
    assert row["phase"] == "Pending"


@dataclass
class _Waiting:
    reason: str


def test_pod_env_is_redacted():
    pod = make_pod(
        spec=PodSpec(
            containers=[
                ContainerSpec(
                    env=[EnvVar("DB_URL", "postgresql://u:p@db:5432/x"), EnvVar("FEE_BPS", "250")]
                )
            ]
        )
    )
    env = pod_env([pod])
    assert env["DB_URL"]["redacted"] is True
    assert env["FEE_BPS"] == {"value": "250"}


@dataclass
class InvolvedObject:
    kind: str = "Pod"
    name: str = "payments-api-6b6594db96-abcde"


@dataclass
class Event:
    reason: str = "BackOff"
    type: str = "Warning"
    count: int = 7
    message: str = "Back-off restarting failed container"
    last_timestamp: datetime = NOW
    involved_object: InvolvedObject = field(default_factory=InvolvedObject)


def test_event_digest_marks_warnings_and_truncates():
    [row] = event_digest([Event(message="x" * 900)])
    assert row["warning"] is True
    assert len(row["message"]) == 500
    assert row["object"] == "Pod/payments-api-6b6594db96-abcde"


@dataclass
class DeployStatus:
    observed_generation: int = 3
    updated_replicas: int = 1
    ready_replicas: int = 0
    available_replicas: int = 0
    conditions: list[Condition] = field(
        default_factory=lambda: [Condition("Progressing", "False", "ProgressDeadlineExceeded")]
    )


@dataclass
class DeploySpec:
    replicas: int = 1


@dataclass
class Deployment:
    metadata: Meta = field(default_factory=Meta)
    status: DeployStatus = field(default_factory=DeployStatus)
    spec: DeploySpec = field(default_factory=DeploySpec)


def test_deployment_state_flags_stalled_rollout():
    [row] = deployment_state([Deployment()])
    assert row["ready"] == 0
    assert row["progressing"] == "ProgressDeadlineExceeded"
    assert row["generation"] == row["observed_generation"]


def test_summarise_aggregates_the_incident_signals():
    pod = make_pod(
        status=PodStatus(
            conditions=[Condition("Ready", "False")],
            container_statuses=[
                ContainerStatus(
                    restart_count=3, last_state=LastState(terminated=Terminated())
                )
            ],
        )
    )
    pods = pod_inventory([pod])
    events = event_digest([Event()])
    summary = summarise(pods, events)
    assert summary["pods_total"] == 1
    assert summary["pods_ready"] == 0
    assert summary["restarts_total"] == 3
    assert summary["terminated_reasons"] == ["OOMKilled"]
    assert summary["warning_events"] == 1


# -- event scoping ------------------------------------------------------------


def test_events_from_pods_that_no_longer_exist_are_dropped():
    """A namespace's event history belongs to every earlier incident."""
    from types import SimpleNamespace as NS

    from changemedic.collectors.k8s import relevant_events

    current = NS(metadata=NS(name="payments-api-68dc-aaa"))

    def event(name: str, reason: str):
        return NS(reason=reason, involved_object=NS(kind="Pod", name=name), type="Warning")

    kept = relevant_events(
        [
            event("payments-api-68dc-aaa", "Unhealthy"),
            event("payments-api-f57f-bbb", "Unhealthy"),  # a ReplicaSet from an earlier run
            event("payments-api", "ScalingReplicaSet"),
        ],
        [current],
        "payments-api",
    )
    assert [e.involved_object.name for e in kept] == ["payments-api-68dc-aaa", "payments-api"]


def test_identical_events_are_cited_once():
    from changemedic.collectors.k8s import event_digest

    rows = event_digest(
        [
            Event(reason="Failed", message="pull failed", last_timestamp=NOW),
            Event(reason="Failed", message="pull failed", last_timestamp=NOW),
            Event(reason="Failed", message="pull failed", count=7, last_timestamp=NOW),
        ]
    )
    assert len(rows) == 1
    assert rows[0]["count"] == 7
