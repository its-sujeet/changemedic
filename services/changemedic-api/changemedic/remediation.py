"""Stages 7 and 8: act on the hypothesis, then prove the action worked.

Two rules shape this module:

  * The policy engine decides *whether* we may act (``policies.decide``); this
    module only knows *how* to carry the action out. Keeping them apart is what
    makes "we rolled back at 02:14" auditable against a policy file.
  * An action is not a fix until stage 8 observes the fault gone. Anything else
    is a status update, so ``verified`` stays false until then.

Executable actions (the ones named in ``deploy/policies.yaml``):

  rollback_release  re-apply the last-good manifest, or ``helm rollback`` when a
                    helm binary and a release are both available
  revert_image      same manifest apply, restricted to the container image
  patch_resources   raise the container's resource limits back to last-good

Every action is recorded in the deployment ledger afterwards, so the next
incident diffs against what is actually running.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import Settings, get_settings
from .ledger import deployment_values, record_deployment
from .metrics import collect
from .regression import Check, run_checks
from .regression import verdict as regression_verdict
from .reproduce import observed_fault_class
from .schemas import DeployEvent

log = logging.getLogger("changemedic.remediation")

SUPPORTED_ACTIONS = ("rollback_release", "revert_image", "patch_resources")


class RemediationBlocked(RuntimeError):
    def __init__(self, reasons: list[str]) -> None:
        self.reasons = reasons
        super().__init__("; ".join(reasons))


@dataclass(frozen=True)
class RemediationPlan:
    incident_id: str
    action: str
    namespace: str
    service: str
    release: str
    target_revision: int | None
    target_image: str
    manifest: str
    reason: str
    # Which fault this action is supposed to remove. Stage 8 needs it: a
    # `code_regression` cannot be verified from pod state, because the pods were
    # healthy while it was happening.
    fault_class: str = ""
    # For patch_resources: the values to restore, e.g. {"memory": "256Mi"}.
    resource_limits: dict[str, str] = field(default_factory=dict)
    # The restored values document, so the next change set has a real baseline
    # instead of diffing against an empty document.
    values: dict[str, Any] = field(default_factory=dict)
    # The project's regression suite: replayed after the fault is gone, so "the
    # fix worked" also means "nothing else broke".
    checks: tuple[Check, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "namespace": self.namespace,
            "service": self.service,
            "release": self.release,
            "target_revision": self.target_revision,
            "target_image": self.target_image,
            "resource_limits": self.resource_limits,
            "reason": self.reason,
            "fault_class": self.fault_class,
            "regression_checks": [check.as_dict() for check in self.checks],
        }


@dataclass
class ActionResult:
    status: str  # applied | skipped | error
    action: str
    detail: str = ""
    method: str = ""
    applied_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "action": self.action,
            "detail": self.detail,
            "method": self.method,
            "applied_at": self.applied_at.isoformat(timespec="seconds"),
            "evidence": self.evidence,
        }


@dataclass
class VerificationResult:
    verified: bool
    detail: str
    observed_fault_class: str | None = None
    replay: dict[str, Any] | None = None
    # Stage 8's second half: the project's regression suite, one entry per check.
    checks: list[dict[str, Any]] = field(default_factory=list)
    at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def as_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "detail": self.detail,
            "observed_fault_class": self.observed_fault_class,
            "replay": self.replay,
            "regression_checks": self.checks,
            "checked_at": self.at.isoformat(timespec="seconds"),
        }


class ActionExecutor(Protocol):
    def apply(self, plan: RemediationPlan) -> ActionResult: ...

    def verify(self, plan: RemediationPlan, *, expected_healthy: bool = True) -> VerificationResult: ...


# -- planning -----------------------------------------------------------------


def _image_of(values: dict[str, Any], fallback: str) -> str:
    image = values.get("image") or {}
    if isinstance(image, dict) and image.get("repository"):
        tag = image.get("tag") or ""
        return f"{image['repository']}:{tag}" if tag else str(image["repository"])
    return fallback


def plan_remediation(
    *,
    incident: Any,
    decision: Any,
    policy: Any,
    current: Any | None,
    last_good: Any | None,
    settings: Settings | None = None,
    checks: list[Check] | None = None,
) -> RemediationPlan:
    """Turn a policy decision into a concrete, bounded action."""
    settings = settings or get_settings()
    reasons: list[str] = []

    if not decision.allowed:
        reasons.append(decision.reason)
    if policy is None:
        reasons.append("no policy matched this fault class")
    elif policy.action not in SUPPORTED_ACTIONS:
        reasons.append(f"action '{policy.action}' has no executor")
    if last_good is None:
        reasons.append("no last-good deployment to restore")
    elif not getattr(last_good, "manifest_yaml", ""):
        # `helm rollback <revision>` needs the revision, not the manifest: Helm
        # still has the release history. Requiring a captured manifest here
        # would block the one action that can always be taken, on installs whose
        # CI reported images only.
        helm_can_rollback = (
            policy.action == "rollback_release"
            and getattr(last_good, "helm_revision", None) is not None
            and shutil.which("helm") is not None
        )
        if not helm_can_rollback:
            reasons.append("the last-good deployment has no captured manifest")
    if current is None:
        reasons.append("no current deployment recorded")

    if reasons:
        raise RemediationBlocked(reasons)

    values = deployment_values(last_good)
    limits = ((values.get("resources") or {}).get("limits") or {}) if values else {}

    if policy.action == "patch_resources":
        memory = str(limits.get("memory", ""))
        if not memory:
            raise RemediationBlocked(
                ["last-good deployment has no memory limit to restore"]
            )
        constraint = (policy.constraints or {}).get("max_memory")
        if constraint and not _memory_within(memory, str(constraint)):
            raise RemediationBlocked(
                [f"restoring {memory} would exceed the policy ceiling {constraint}"]
            )

    return RemediationPlan(
        incident_id=incident.id,
        action=policy.action,
        fault_class=getattr(incident, "fault_class", "") or "",
        namespace=current.namespace,
        service=incident.service,
        release=incident.service,
        target_revision=getattr(last_good, "helm_revision", None),
        target_image=_image_of(values, f"{last_good.image_repo}:{last_good.image_tag}"),
        manifest=last_good.manifest_yaml,
        reason=decision.reason,
        resource_limits={"memory": str(limits["memory"])} if limits.get("memory") else {},
        values=values,
        checks=tuple(checks or ()),
    )


_MEMORY_UNITS = {"Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "K": 1000, "M": 1000**2, "G": 1000**3}


def parse_quantity(value: str) -> int | None:
    """Bytes for a k8s memory quantity ("256Mi", "1G", "512974592")."""
    text = str(value).strip()
    for suffix, factor in _MEMORY_UNITS.items():
        if text.endswith(suffix):
            try:
                return int(float(text[: -len(suffix)]) * factor)
            except ValueError:
                return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _memory_within(value: str, ceiling: str) -> bool:
    got, limit = parse_quantity(value), parse_quantity(ceiling)
    return got is not None and limit is not None and got <= limit


# -- live executor ------------------------------------------------------------


def _clients(kubeconfig: str = ""):
    from kubernetes import client

    from .kube import api_client

    api = api_client(kubeconfig)
    return client.CoreV1Api(api), client.AppsV1Api(api)


def _helm_error(stderr: str, limit: int = 400) -> str:
    """helm's stderr, minus the warnings that would bury the cause.

    helm emits a group/world-readable kubeconfig warning before the real error;
    at 400 characters those warnings filled the whole stage detail, so an
    incident page could show a failed rollback without saying why.
    """
    lines = [line.strip() for line in (stderr or "").splitlines()]
    kept = [line for line in lines if line and not line.startswith("WARNING:")]
    return ("\n".join(kept) or "helm exited non-zero without a message")[:limit]


class KubeExecutor:
    """Applies remediation plans to the live cluster."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        kubeconfig: str = "",
        probe: Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.kubeconfig = kubeconfig
        self.probe = probe
        self._prefer_helm = shutil.which("helm") is not None

    @property
    def _helm(self) -> list[str]:
        """The helm command, pinned to the project's cluster when it has one."""
        return ["helm"] + (["--kubeconfig", self.kubeconfig] if self.kubeconfig else [])

    # -- apply ------------------------------------------------------------

    def apply(self, plan: RemediationPlan) -> ActionResult:
        try:
            if plan.action not in SUPPORTED_ACTIONS:
                return ActionResult("skipped", plan.action, "no executor for this action")
            # Prefer Helm whenever it is present: these objects are Helm-managed,
            # and a direct API write creates a field-manager entry that makes the
            # next `helm upgrade` fail with a conflict. A rollback restores the
            # last-good resources as a side effect, which is exactly what
            # patch_resources promises.
            if self._prefer_helm and self._helm_release_exists(plan):
                result = self._helm_rollback(plan)
                if result.status == "applied":
                    return result
                # helm can fail for reasons that say nothing about the workload:
                # its release record is a Secret in the namespace, and an
                # in-cluster ServiceAccount may be allowed to patch the
                # Deployment but not to update that Secret. The plan already
                # carries the last-good manifest, so apply it and let
                # verification judge. helm's error is kept in the detail,
                # because the release state is still the broken revision.
                fallback = (
                    self._patch_resources(plan)
                    if plan.action == "patch_resources"
                    else self._apply_manifest(plan)
                )
                if fallback.status == "applied":
                    fallback.detail = f"{result.detail}; {fallback.detail}"
                    fallback.evidence["helm"] = result.detail
                return fallback
            if plan.action == "patch_resources":
                return self._patch_resources(plan)
            return self._apply_manifest(plan)
        except Exception as exc:  # noqa: BLE001 - a failed action is an outcome
            log.warning("remediation of %s failed: %s", plan.incident_id, exc)
            return ActionResult(
                "error", plan.action, f"{type(exc).__name__}: {exc}"
            )

    def _helm_release_exists(self, plan: RemediationPlan) -> bool:
        if shutil.which("helm") is None:
            return False
        result = subprocess.run(
            [*self._helm, "-n", plan.namespace, "status", plan.release, "-o", "json"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0

    def _helm_rollback(self, plan: RemediationPlan) -> ActionResult:
        revision = plan.target_revision
        if revision is None:
            return self._apply_manifest(plan)
        result = subprocess.run(
            [*self._helm, "-n", plan.namespace, "rollback", plan.release, str(revision), "--wait"],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        if result.returncode != 0:
            return ActionResult(
                "error",
                plan.action,
                f"helm rollback failed: {_helm_error(result.stderr)}",
                method="helm",
            )
        return ActionResult(
            "applied",
            plan.action,
            f"helm rollback {plan.release} -> revision {revision}",
            method="helm",
            evidence={"stdout": result.stdout.strip()[:400]},
        )

    def _apply_manifest(self, plan: RemediationPlan) -> ActionResult:

        core, _apps = _clients(self.kubeconfig)
        docs = _rewrite_namespace_docs(plan.manifest, plan.namespace)
        applied = _apply_documents(core, docs, plan.namespace)
        return ActionResult(
            "applied",
            plan.action,
            f"applied last-good manifest ({len(applied)} object(s)) to {plan.namespace}",
            method="api-apply",
            evidence={"applied": applied, "image": plan.target_image},
        )

    def _patch_resources(self, plan: RemediationPlan) -> ActionResult:

        _core, apps = _clients(self.kubeconfig)
        deployment = apps.read_namespaced_deployment(plan.service, plan.namespace)
        containers = deployment.spec.template.spec.containers
        if not containers:
            return ActionResult("error", plan.action, "deployment has no containers")
        patch = {
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "name": containers[0].name,
                                "resources": {
                                    "limits": dict(plan.resource_limits),
                                },
                            }
                        ]
                    }
                }
            }
        }
        # Fallback path only (no helm binary, e.g. a slim in-cluster image).
        # This write records this client as a field manager, so the next
        # `helm upgrade` needs --force-conflicts; scripts/ci-deploy.sh passes it.
        apps.patch_namespaced_deployment(plan.service, plan.namespace, patch)
        return ActionResult(
            "applied",
            plan.action,
            f"restored limits {plan.resource_limits} on {plan.service}",
            method="patch",
            evidence={"patch": patch},
        )

    # -- verify -----------------------------------------------------------

    def _finish(
        self,
        plan: RemediationPlan,
        ok: bool,
        detail: str,
        *,
        observed: str | None = None,
        replay: dict[str, Any] | None = None,
    ) -> VerificationResult:
        """Attach the regression suite to a fault-gone verdict.

        The two halves answer different questions and are reported separately:
        ``ok`` is "the fault this incident was about is gone", the suite is
        "the fix did not break anything else". A failing check fails the stage
        even when the fault itself is gone — a regression introduced by a
        rollback is exactly the incident you do not want to call resolved.
        """
        result = VerificationResult(
            verified=ok, detail=detail, observed_fault_class=observed, replay=replay
        )
        if not ok:
            return result

        if not plan.checks:
            result.detail = detail + "; no regression checks configured"
            return result

        try:
            from .reproduce import service_url

            with service_url(plan.namespace, plan.service, 80, kubeconfig=self.kubeconfig) as base:
                results = run_checks(list(plan.checks), base)
            # Log checks need no service port; add them after the HTTP checks so
            # a rollback that removes 5xx but leaves the exception fails stage 8.
            if any(check.log_absent for check in plan.checks) and self.settings.loki_url:
                import httpx

                def loki_get(path: str, params: dict[str, str]):
                    response = httpx.get(
                        self.settings.loki_url.rstrip("/") + path,
                        params=params, timeout=4.0,
                    )
                    response.raise_for_status()
                    return response.json()

                log_checks = [c for c in plan.checks if c.log_absent]
                results.extend(
                    run_checks(
                        log_checks, "http://unused",
                        loki_get=loki_get, namespace=plan.namespace,
                    )
                )
        except Exception as exc:  # noqa: BLE001 - an unreachable service is a failed check
            result.verified = False
            result.detail = f"{detail}; regression suite could not run: {exc}"
            return result

        for item in results:
            if not item.get("ok"):
                log.warning("regression check failed: %s: %s", item.get("name"), item.get("detail"))
        suite_ok, suite_detail = regression_verdict(results, configured=len(plan.checks))
        result.checks = results
        result.verified = suite_ok
        result.detail = f"{detail}; {suite_detail}"
        return result

    def verify(
        self, plan: RemediationPlan, *, expected_healthy: bool = True, timeout: int = 180
    ) -> VerificationResult:
        from .collectors.k8s import deployment_state, event_digest, pod_inventory, summarise

        core, apps = _clients(self.kubeconfig)
        deadline = time.time() + timeout
        summary: dict[str, Any] = {}
        deployment: list[dict[str, Any]] = []
        streak = 0
        settled = False

        while time.time() < deadline:
            pods = core.list_namespaced_pod(
                plan.namespace, label_selector=f"app.kubernetes.io/name={plan.service}"
            ).items
            events = core.list_namespaced_event(plan.namespace).items
            summary = summarise(pod_inventory(pods), event_digest(events))
            deployment = deployment_state(apps.list_namespaced_deployment(plan.namespace).items)
            observed = observed_fault_class(summary, deployment)
            if observed in (None, "healthy"):
                streak += 1
                if streak >= 2:
                    if plan.fault_class in TRAFFIC_FAULTS:
                        # Pod state is not evidence for this class; measure it the
                        # same way the fault was found — but not over the window
                        # that still contains the failing minutes. A 5m rate read
                        # seconds after a rollback is mostly pre-fix traffic, and
                        # would fail every correct remediation.
                        if not settled:
                            settle = max(0, int(self.settings.verify_settle_seconds))
                            if settle:
                                time.sleep(min(settle, max(1, timeout // 2)))
                            settled = True
                        measurement = collect(
                            plan.namespace,
                            plan.service,
                            summary=summary,
                            settings=self.settings,
                            probe=self.probe,
                            kubeconfig=self.kubeconfig,
                            window=self.settings.verify_window,
                        )
                        ok, detail = traffic_verdict(plan.fault_class, measurement)
                        return self._finish(
                            plan, ok, detail, observed=observed, replay=measurement
                        )
                    return self._finish(
                        plan, True, "pods Ready, no failure signature observed", observed=observed
                    )
            else:
                # Old pods are still terminating during a rollout; keep waiting
                # rather than calling the fix broken while it is still applying.
                streak = 0
            time.sleep(3)

        observed = observed_fault_class(summary, deployment)
        return VerificationResult(
            verified=False,
            detail=f"fault still observable after remediation: {observed}",
            observed_fault_class=observed,
        )


# Faults whose evidence is traffic, not pod state. Verifying these from
# readiness would be circular: readiness was true the whole time.
TRAFFIC_FAULTS = ("code_regression",)
# Same threshold the correlator uses to call it a regression, and the same one
# `replay_charge` uses, so "fault present" and "fault gone" are one definition.
MAX_ERROR_RATE = 0.2


def traffic_verdict(fault_class: str, measurement: dict[str, Any]) -> tuple[bool, str]:
    """Decide a traffic fault from a measurement. Pure, so it is testable."""
    rate = measurement.get("error_rate")
    if rate is None:
        return (
            False,
            f"{fault_class} cannot be verified from pod state, and no traffic "
            f"measurement was possible ({measurement.get('detail') or 'no detail'})",
        )
    source = measurement.get("source", "?")
    # A probe reports how many requests it sent; Prometheus reports a rate over
    # a window and has no request count, which used to render as "of None
    # replayed request(s)".
    requests = measurement.get("requests")
    window = measurement.get("window_seconds")
    if isinstance(requests, int):
        scope = f"{requests} replayed request(s)"
    else:
        scope = f"the last {window or '?'}s"
    if float(rate) > MAX_ERROR_RATE:
        return (
            False,
            f"fault still observable: {float(rate):.0%} error rate over {scope} "
            f"({source} measurement)",
        )
    return (
        True,
        f"pods Ready and {float(rate):.0%} error rate over {scope} ({source} measurement)",
    )


def _rewrite_namespace_docs(manifest: str, namespace: str):
    from .reproduce import _rewrite_namespace

    return _rewrite_namespace(manifest, namespace)


def _apply_documents(core, docs, namespace: str) -> list[str]:
    from .reproduce import _apply

    return _apply(core, docs, namespace)


# -- ledger bookkeeping -------------------------------------------------------


def record_action(
    db: Any,
    incident: Any,
    plan: RemediationPlan,
    result: ActionResult,
    *,
    failing: Any | None = None,
    project_id: str = "",
) -> None:
    """A remediation is a deployment: the ledger must say so.

    The deployment being rolled back is marked ``failed`` afterwards, because
    the generic "the previous release was healthy" rule would otherwise record a
    known-broken revision as the thing to roll back to next time.
    """
    if result.status != "applied":
        return
    record_deployment(
        db,
        DeployEvent(
            service=plan.service,
            namespace=plan.namespace,
            image=plan.target_image,
            helm_revision=plan.target_revision,
            commit_sha="",
            values=plan.values or None,
            manifest=plan.manifest,
            deployed_by=f"changemedic/{result.method}",
            status="deployed",
        ),
        project_id=project_id,
    )
    if failing is not None:
        failing.status = "failed"
        failing.is_last_good = False
        db.add(failing)
        db.commit()


def record_remediation(
    capsule,
    plan: RemediationPlan,
    action: ActionResult | None = None,
    verification: VerificationResult | None = None,
) -> None:
    """Persist proposal/action/verification and re-seal the capsule."""
    import json

    payload: dict[str, Any] = {"plan": plan.as_dict()}
    if action is not None:
        payload["action"] = action.as_dict()
    if verification is not None:
        payload["verification"] = verification.as_dict()
    capsule.write_json("remediation.json", payload)
    if verification is not None and verification.replay is not None:
        capsule.write_json("verify/metrics.json", verification.replay)

    path = capsule.path("capsule.json")
    document = json.loads(path.read_text())
    # A compact summary next to `reproduction`, so the API, the console and a
    # reviewer get the decision/action/verdict without opening remediation.json.
    # Derived only: the artifact stays the source of truth.
    document["remediation"] = {
        "action": plan.action,
        "fault_class": plan.fault_class,
        "reason": plan.reason,
        "target_revision": plan.target_revision,
        "status": action.status if action is not None else "proposed",
        "detail": action.detail if action is not None else "",
        "method": action.method if action is not None else "",
        "verified": bool(verification.verified) if verification else False,
        "verification": verification.detail if verification else "",
        "artifact": "remediation.json",
    }
    document["verification"] = {
        "verified": bool(verification.verified) if verification else False,
        "status": (
            "verified"
            if verification and verification.verified
            else "failed"
            if verification
            else "pending"
        ),
        "at": verification.at.isoformat(timespec="seconds") if verification else "",
        "artifact": "remediation.json",
    }
    path.write_text(json.dumps(document, indent=2) + "\n")
    capsule.seal()
