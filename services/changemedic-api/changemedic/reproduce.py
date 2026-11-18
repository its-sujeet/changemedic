"""Stage 6: reproduce the hypothesis in an isolated namespace.

The point is falsifiability. A hypothesis that says "memory was lowered to 32Mi
and that OOM-killed the container" is only worth something if we can re-create
the failing revision somewhere harmless and watch it fail the same way.

Isolation is a namespace, not a second cluster:

    cm-repro-<incident-suffix>
      + ResourceQuota      (cpu/memory/pods ceiling)
      + LimitRange         (defaults so a bursting pod cannot take the node)
      + NetworkPolicy      (deny all, allow same-namespace only)
      + label expiry       (operator or cron can reap; we also delete always)

The manifest under test is the one captured from the cluster at deploy time
(``Deployment.manifest_yaml``), not a re-render of today's chart: the evidence
must be the artifact that actually ran.

``plan_reproduction`` is pure and ``Runner`` is injectable, so the whole stage is
tested without a cluster.
"""

from __future__ import annotations

import json
import logging
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import yaml

from .config import Settings, get_settings
from .correlate.engine import CRASH_REASONS, IMAGE_PULL_REASONS

log = logging.getLogger("changemedic.reproduce")

# Kinds we never copy into the reproduction namespace: cluster-scoped objects
# would either fail or collide with the real cluster.
CLUSTER_SCOPED = {
    "Namespace",
    "ClusterRole",
    "ClusterRoleBinding",
    "CustomResourceDefinition",
    "PersistentVolume",
    "StorageClass",
    "MutatingWebhookConfiguration",
    "ValidatingWebhookConfiguration",
    "APIService",
}

QUOTA = {
    "pods": "4",
    "requests.cpu": "1",
    "requests.memory": "512Mi",
    "limits.cpu": "2",
    "limits.memory": "1Gi",
}

LIMIT_RANGE = {
    "default": {"cpu": "500m", "memory": "256Mi"},
    "defaultRequest": {"cpu": "50m", "memory": "64Mi"},
}


class ReproductionBlocked(RuntimeError):
    """The incident cannot be reproduced, and we can say exactly why."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__("; ".join(reasons))


@dataclass(frozen=True)
class ReproductionPlan:
    incident_id: str
    namespace: str
    service: str
    source_namespace: str
    expected_fault_class: str
    manifest: str
    ttl_minutes: int = 30
    wait_seconds: int = 90
    # A fresh namespace always starts NotReady. Judging the revision before the
    # probes have had a chance to pass calls every reproduction a readiness
    # failure, so nothing is accepted until this much wall clock has passed.
    settle_seconds: int = 15
    # code_regression cannot be seen in pod state; it needs traffic.
    replay: dict[str, Any] | None = None

    def documents(self) -> list[dict[str, Any]]:
        """Manifest documents rewritten into the reproduction namespace."""
        return _rewrite_namespace(self.manifest, self.namespace)


@dataclass
class ReproductionResult:
    status: str  # confirmed | not_reproduced | error | blocked
    expected_fault_class: str | None
    observed_fault_class: str | None = None
    detail: str = ""
    namespace: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    replay: dict[str, Any] | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "confirmed": self.confirmed,
            "expected_fault_class": self.expected_fault_class,
            "observed_fault_class": self.observed_fault_class,
            "detail": self.detail,
            "namespace": self.namespace,
            "evidence": self.evidence,
            "replay": self.replay,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "finished_at": (self.finished_at or datetime.now(UTC)).isoformat(timespec="seconds"),
        }


def settled_fault(
    observed: str | None, streak: int, elapsed: float, settle_seconds: int
) -> bool:
    """Is this observation worth acting on?

    ``streak`` is how many consecutive polls agreed; the settle window is what
    stops a startup NotReady (the readiness probe's initial delay plus its
    failure threshold) from being reported as the fault under test.
    """
    return bool(observed) and streak >= 2 and elapsed >= settle_seconds


class Runner(Protocol):
    def run(self, plan: ReproductionPlan) -> ReproductionResult: ...


# -- planning -----------------------------------------------------------------


def _sanitise(name: str) -> str:
    cleaned = [c if c.isalnum() or c in "-." else "-" for c in name.lower()]
    return ("".join(cleaned).strip("-.") or "repro")[:63].rstrip("-.")


def reproduction_namespace(incident_id: str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    # inc-20261030-195120-d66b -> cm-repro-20261030-195120-d66b: unique per
    # incident, recognisable in `kubectl get ns`, and 63 chars at worst.
    suffix = incident_id.removeprefix("inc-")
    return _sanitise(f"{settings.repro_namespace_prefix}{suffix}")


def plan_reproduction(
    *,
    incident: Any,
    current: Any | None,
    settings: Settings | None = None,
    allowed_namespaces: list[str] | None = None,
    probe: Any | None = None,
) -> ReproductionPlan:
    """Decide whether this incident can be reproduced, and how.

    Raises ``ReproductionBlocked`` when an honest reproduction is impossible.
    Guessing here would make every later "confirmed" meaningless.

    ``allowed_namespaces`` is the *project's* guardrail (``policies.guardrails``
    after the project's own document is applied), not the process-wide one: with
    several projects, the process list is only a default. ``probe`` describes the
    request a traffic fault needs; without one, a code regression can be
    reproduced but not measured, so no replay is planned and the stage records a
    hole instead of inventing an endpoint.
    """
    settings = settings or get_settings()
    allowed = (
        list(allowed_namespaces)
        if allowed_namespaces is not None
        else list(settings.allowed_namespaces)
    )
    reasons: list[str] = []

    if settings.mode == "observe":
        reasons.append("mode=observe never touches a cluster")
    if not getattr(incident, "fault_class", None):
        reasons.append("no fault class to reproduce")
    if current is None:
        reasons.append("no deployment recorded for this service")
    else:
        if not getattr(current, "manifest_yaml", ""):
            reasons.append("no manifest captured for the failing revision")
        if getattr(current, "namespace", "") not in allowed:
            reasons.append(
                f"namespace {current.namespace!r} is outside the allowed set {allowed}"
            )

    namespace = reproduction_namespace(incident.id, settings)
    if namespace == getattr(current, "namespace", None):
        reasons.append("reproduction namespace would collide with the live one")

    if incident.fault_class == "code_regression" and probe is None:
        # A traffic fault is invisible in pod state. Without a probe the replayed
        # revision would look healthy and stage 6 would report "not reproduced"
        # for a reason that is about our measurement, not about the code.
        reasons.append(
            "no probe configured for this project: a traffic fault cannot be "
            "reproduced without one (set the probe to the request that fails)"
        )

    if reasons:
        raise ReproductionBlocked(reasons)

    fault_class = incident.fault_class
    plan = ReproductionPlan(
        incident_id=incident.id,
        namespace=namespace,
        service=incident.service,
        source_namespace=current.namespace,
        expected_fault_class=fault_class,
        manifest=current.manifest_yaml,
        ttl_minutes=settings.repro_ttl_minutes,
        settle_seconds=settings.repro_settle_seconds,
        replay=_replay_plan(fault_class, probe, settings),
    )
    try:
        documents = plan.documents()
    except Exception as exc:  # noqa: BLE001 - an unparsable manifest is a refused plan
        raise ReproductionBlocked([f"captured manifest could not be parsed: {exc}"]) from exc
    if not documents:
        # Applying nothing and waiting for a signature is how a reproduction
        # burns 90 seconds and then blames the code. Refuse it up front.
        raise ReproductionBlocked(
            ["the captured manifest contains no workload this stage can re-apply"]
        )
    return plan


def _replay_plan(
    fault_class: str | None, probe: Any | None, settings: Settings
) -> dict[str, Any] | None:
    """The replay stage 6 must run to see a traffic fault, or None.

    Only ``code_regression`` needs traffic — every other class is visible in pod
    state. The request itself comes from the project's probe, so the reproduction
    and the verification measure the same endpoint the investigation measured.
    """
    if fault_class != "code_regression" or probe is None:
        return None
    from .projects import replay_for

    return replay_for(probe)


def _rewrite_namespace(manifest: str, namespace: str) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for doc in yaml.safe_load_all(manifest):
        if not isinstance(doc, dict) or not doc.get("kind") or not doc.get("metadata"):
            continue
        if doc["kind"] in CLUSTER_SCOPED:
            continue
        # Helm bookkeeping annotations refer to the original release; copying
        # them would make a second controller believe it owns these objects.
        meta = dict(doc["metadata"])
        meta.pop("managedFields", None)
        meta["namespace"] = namespace
        annotations = {
            k: v
            for k, v in (meta.get("annotations") or {}).items()
            if not k.startswith(("meta.helm.sh/", "deployment.kubernetes.io/"))
        }
        labels = {
            k: v
            for k, v in (meta.get("labels") or {}).items()
            if k != "app.kubernetes.io/managed-by"
        }
        labels["changemedic.io/reproduction"] = "true"
        meta["annotations"] = annotations
        meta["labels"] = labels
        doc["metadata"] = meta
        docs.append(doc)
    return docs


# -- fault signature ----------------------------------------------------------


def observed_fault_class(summary: dict[str, Any], deployment: Any = None) -> str | None:
    """Name the fault visible in the collected state, or None if healthy-ish.

    Same precedence as the correlator: a more specific reason wins.
    """
    waiting = " ".join(summary.get("waiting_reasons") or [])
    terminated = " ".join(summary.get("terminated_reasons") or [])
    ready = int(summary.get("pods_ready") or 0)
    total = int(summary.get("pods_total") or 0)

    if any(reason in waiting for reason in IMAGE_PULL_REASONS):
        return "image_pull"
    if "OOMKilled" in terminated:
        return "oom_killed"
    if any(reason in waiting for reason in CRASH_REASONS):
        return "crash_loop"

    deps = deployment if isinstance(deployment, list) else [deployment] if deployment else []
    stalled = any(d.get("progressing") == "ProgressDeadlineExceeded" for d in deps)
    ready_replicas = max((int(d.get("ready") or 0) for d in deps), default=ready)
    if total and ready < total and (stalled or ready_replicas == 0):
        return "readiness_failure"
    if total and ready == total and not waiting:
        return "healthy"
    return None


# -- live runner --------------------------------------------------------------


def _clients(kubeconfig: str = ""):
    from .kube import core_v1

    return core_v1(kubeconfig)


def _apply(core, docs: list[dict[str, Any]], namespace: str) -> list[str]:
    """Create or replace each document in the reproduction namespace.

    Only the kinds a workload chart actually renders are handled; anything else
    is reported as skipped rather than silently dropped.
    """
    from kubernetes import client
    from kubernetes.client.rest import ApiException

    # Same cluster as the core client handed in, never the process default.
    api = getattr(core, "api", None) or getattr(core, "api_client", None)
    apps = client.AppsV1Api(api)
    applied: list[str] = []

    def upsert(read, create, replace, name, kind):
        try:
            read(name, namespace)
        except ApiException as exc:
            if exc.status != 404:
                raise
            create(namespace, _without_status(doc, kind))
        else:
            replace(name, namespace, _without_status(doc, kind))
        applied.append(f"{kind}/{name}")

    for doc in docs:
        kind = doc["kind"]
        name = doc["metadata"]["name"]
        if kind == "Service":
            upsert(core.read_namespaced_service, core.create_namespaced_service,
                   core.replace_namespaced_service, name, kind)
        elif kind == "Deployment":
            upsert(apps.read_namespaced_deployment, apps.create_namespaced_deployment,
                   apps.replace_namespaced_deployment, name, kind)
        elif kind == "ConfigMap":
            upsert(core.read_namespaced_config_map, core.create_namespaced_config_map,
                   core.replace_namespaced_config_map, name, kind)
        elif kind == "Secret":
            upsert(core.read_namespaced_secret, core.create_namespaced_secret,
                   core.replace_namespaced_secret, name, kind)
        else:
            applied.append(f"{kind}/{name} (skipped: unsupported kind)")
    return applied


def _without_status(doc: dict[str, Any], kind: str):
    """Build the API body for a manifest document.

    Specs are passed through as plain dicts: the client serialises them as-is,
    and skipping model deserialisation keeps this tolerant of chart fields we do
    not model.
    """
    from kubernetes import client

    raw_meta = {
        k: v
        for k, v in doc["metadata"].items()
        if k in ("name", "generateName", "labels", "annotations", "namespace")
    }
    meta = client.V1ObjectMeta(**raw_meta)
    spec = doc.get("spec")
    if kind == "Service":
        return client.V1Service(metadata=meta, spec=spec)
    if kind == "Deployment":
        return client.V1Deployment(metadata=meta, spec=spec)
    if kind == "ConfigMap":
        return client.V1ConfigMap(
            metadata=meta, data=doc.get("data"), binary_data=doc.get("binaryData")
        )
    if kind == "Secret":
        return client.V1Secret(
            metadata=meta, data=doc.get("data"), string_data=doc.get("stringData"),
            type=doc.get("type"),
        )
    raise ValueError(f"unsupported kind: {kind}")


def _quota_body(namespace: str, ttl_minutes: int):
    from kubernetes import client

    return client.V1ResourceQuota(
        metadata=client.V1ObjectMeta(
            name="cm-repro-quota",
            namespace=namespace,
            labels={
                "app.kubernetes.io/part-of": "changemedic",
                "changemedic.io/reproduction": "true",
            },
            annotations={"changemedic.io/ttl-minutes": str(ttl_minutes)},
        ),
        spec=client.V1ResourceQuotaSpec(hard=dict(QUOTA)),
    )


def _limit_range_body(namespace: str):
    from kubernetes import client

    return client.V1LimitRange(
        metadata=client.V1ObjectMeta(
            name="cm-repro-limits",
            namespace=namespace,
            labels={"changemedic.io/reproduction": "true"},
        ),
        spec=client.V1LimitRangeSpec(
            limits=[
                client.V1LimitRangeItem(
                    type="Container",
                    default=dict(LIMIT_RANGE["default"]),
                    default_request=dict(LIMIT_RANGE["defaultRequest"]),
                )
            ]
        ),
    )


def _netpol_body(namespace: str):
    from kubernetes import client

    return client.V1NetworkPolicy(
        metadata=client.V1ObjectMeta(
            name="cm-repro-deny-ingress",
            namespace=namespace,
            labels={"changemedic.io/reproduction": "true"},
        ),
        spec=client.V1NetworkPolicySpec(
            pod_selector=client.V1LabelSelector(),
            policy_types=["Ingress"],
            ingress=[
                client.V1NetworkPolicyIngressRule(
                    _from=[
                        client.V1NetworkPolicyPeer(
                            pod_selector=client.V1LabelSelector()
                        )
                    ]
                )
            ],
        ),
    )


@contextmanager
def service_url(
    namespace: str, service: str, port: int = 80, *, kubeconfig: str = ""
) -> Iterator[str]:
    """Reach the project's service from wherever this process runs.

    In-cluster: plain service DNS. On a workstation: `kubectl port-forward`,
    which we own and must always tear down. A named kubeconfig pins the tunnel
    to the project's cluster, so two projects on two clusters do not collide.
    """
    import os

    if os.environ.get("KUBERNETES_SERVICE_HOST") and not kubeconfig:
        yield f"http://{service}.{namespace}.svc.cluster.local:{port}"
        return

    if shutil.which("kubectl") is None:
        raise RuntimeError("kubectl not found; cannot reach a reproduction service from a host")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        local_port = probe.getsockname()[1]

    command = ["kubectl"]
    if kubeconfig:
        command += ["--kubeconfig", kubeconfig]
    command += [
        "-n",
        namespace,
        "port-forward",
        f"svc/{service}",
        f"{local_port}:{port}",
    ]

    proc = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("port-forward exited before the tunnel opened")
            try:
                with socket.create_connection(("127.0.0.1", local_port), timeout=1):
                    break
            except OSError:
                time.sleep(0.3)
        else:
            raise RuntimeError("port-forward did not open within 20s")
        yield f"http://127.0.0.1:{local_port}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - best effort
            proc.kill()


class KubeRunner:
    """Runs a reproduction against the live cluster."""

    def __init__(
        self, *, settings: Settings | None = None, kubeconfig: str = ""
    ) -> None:
        self.settings = settings or get_settings()
        self.kubeconfig = kubeconfig
        self._api = None

    @property
    def api(self):
        """The project's API client, built once per runner."""
        if self._api is None:
            from .kube import api_client

            self._api = api_client(self.kubeconfig)
        return self._api

    def run(self, plan: ReproductionPlan) -> ReproductionResult:
        result = ReproductionResult(
            status="error",
            expected_fault_class=plan.expected_fault_class,
            namespace=plan.namespace,
        )
        from kubernetes import client

        core = client.CoreV1Api(self.api)
        try:
            self._prepare(core, plan.namespace, plan.ttl_minutes, plan.documents())
            result.evidence["applied"] = [
                f"{d['kind']}/{d['metadata']['name']}" for d in plan.documents()
            ]

            summary, deployment = self._wait_for_signature(core, plan)
            result.evidence["summary"] = summary
            observed = observed_fault_class(summary, deployment)

            if plan.replay and observed == "healthy":
                replay = self.replay(plan)
                result.replay = replay
                observed = "code_regression" if replay["error_rate"] > 0.2 else "healthy"

            result.observed_fault_class = observed
            if observed == plan.expected_fault_class:
                result.status = "confirmed"
                result.detail = f"{observed} reproduced in {plan.namespace}"
            elif observed == "healthy":
                result.status = "not_reproduced"
                result.detail = (
                    f"revision stayed healthy in {plan.namespace}; "
                    f"expected {plan.expected_fault_class}"
                )
            else:
                result.status = "not_reproduced"
                result.detail = (
                    f"observed {observed} instead of {plan.expected_fault_class}"
                )
        except ReproductionBlocked as exc:  # pragma: no cover - planning raises earlier
            result.status = "blocked"
            result.detail = str(exc)
        except Exception as exc:  # noqa: BLE001 - a failed reproduction is an outcome
            result.status = "error"
            result.detail = f"{type(exc).__name__}: {exc}"
            log.warning("reproduction of %s failed: %s", plan.incident_id, exc)
        finally:
            try:
                core.delete_namespace(plan.namespace, body=client.V1DeleteOptions())
                result.evidence["namespace_deleted"] = plan.namespace
            except Exception as exc:  # noqa: BLE001 - namespace may never have existed
                result.evidence["namespace_deleted"] = f"failed: {exc}"
            result.finished_at = datetime.now(UTC)
        return result

    def _prepare(self, core, namespace: str, ttl_minutes: int, docs: list[dict[str, Any]]) -> None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        body = client.V1Namespace(
            metadata=client.V1ObjectMeta(
                name=namespace,
                labels={
                    "app.kubernetes.io/part-of": "changemedic",
                    "changemedic.io/reproduction": "true",
                    "pod-security.kubernetes.io/enforce": "baseline",
                },
                annotations={"changemedic.io/ttl-minutes": str(ttl_minutes)},
            )
        )
        try:
            core.create_namespace(body)
        except ApiException as exc:
            if exc.status != 409:
                raise

        core.create_namespaced_resource_quota(namespace, _quota_body(namespace, ttl_minutes))
        core.create_namespaced_limit_range(namespace, _limit_range_body(namespace))
        networking = client.NetworkingV1Api(self.api)
        networking.create_namespaced_network_policy(namespace, _netpol_body(namespace))
        _apply(core, docs, namespace)

    def _wait_for_signature(self, core, plan: ReproductionPlan):
        """Poll until a fault is seen twice, a different one appears, or time is up.

        Two consecutive observations matter: a pod is briefly NotReady during a
        rollout, and calling that "readiness failure" on the first poll would
        confirm a hypothesis that is not there.
        """
        from kubernetes import client

        from .collectors.k8s import (
            deployment_state,
            event_digest,
            pod_inventory,
            summarise,
        )

        apps = client.AppsV1Api(self.api)
        deadline = time.time() + plan.wait_seconds
        started = time.time()
        summary: dict[str, Any] = {}
        deployment: list[dict[str, Any]] = []
        streak_class: str | None = None
        streak = 0

        while time.time() < deadline:
            pods = core.list_namespaced_pod(
                plan.namespace, label_selector=f"app.kubernetes.io/name={plan.service}"
            ).items
            events = core.list_namespaced_event(plan.namespace).items
            summary = summarise(pod_inventory(pods), event_digest(events))
            deployment = deployment_state(apps.list_namespaced_deployment(plan.namespace).items)

            observed = observed_fault_class(summary, deployment)
            if observed is not None and observed == streak_class:
                streak += 1
            else:
                streak_class, streak = observed, 1 if observed else 0

            if settled_fault(observed, streak, time.time() - started, plan.settle_seconds):
                return summary, deployment
            time.sleep(3)
        return summary, deployment

    def replay(self, plan: ReproductionPlan) -> dict[str, Any]:
        from .replay import replay_requests

        assert plan.replay is not None
        spec = plan.replay
        with service_url(
            plan.namespace, plan.service, kubeconfig=self.kubeconfig
        ) as base_url:
            return replay_requests(
                base_url,
                requests=int(spec.get("requests") or 20),
                method=str(spec.get("method") or "POST"),
                path=str(spec.get("path") or "/charge"),
                headers=spec.get("headers") or None,
                body=spec.get("body")
                if "body" in spec
                else {"amount": float(spec.get("amount") or 5000), "currency": "USD"},
                expect_status_below=int(spec.get("expect_status_below") or 300),
            )


# -- capsule wiring -----------------------------------------------------------


def record_reproduction(capsule, result: ReproductionResult) -> None:
    """Persist the outcome inside the capsule and re-seal it."""
    payload = result.as_dict()
    capsule.write_json("reproduction.json", payload)

    capsule_file = capsule.path("capsule.json")
    capsule_json = json.loads(capsule_file.read_text())
    capsule_json["reproduction"] = {
        "status": payload["status"],
        "confirmed": payload["confirmed"],
        "expected_fault_class": payload["expected_fault_class"],
        "observed_fault_class": payload["observed_fault_class"],
        "namespace": payload["namespace"],
        "detail": payload["detail"],
        "at": payload["finished_at"],
        "artifact": "reproduction.json",
    }
    capsule_file.write_text(json.dumps(capsule_json, indent=2) + "\n")
    capsule.seal()
