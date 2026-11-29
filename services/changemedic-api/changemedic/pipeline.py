"""Investigation pipeline — stages 2 to 5.

    collect -> correlate -> hypothesize -> capsule

Stages are persisted, so a failed investigation is inspectable rather than a
stack trace in a log. The collector is injectable: tests exercise the whole
pipeline without a cluster.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from . import worker_lease
from .capture import NOTE as CAPTURE_NOTE
from .capture import capture as capture_live
from .changeset import build_change_set
from .collectors.capsule import build_capsule
from .collectors.k8s import (
    deployment_state,
    event_digest,
    pod_env,
    pod_inventory,
    relevant_events,
    summarise,
)
from .config import get_settings
from .correlate import Hypothesis, correlate
from .db import SessionLocal
from .incidents import set_stage
from .kube import apps_v1, core_v1
from .ledger import deployment_values, last_good_deployment, latest_deployment
from .metrics import collect as collect_metrics
from .metrics import record_metrics
from .models import Deployment, Incident, Project
from .projects import checks_for, ensure_for_event, get_project, policies_for, probe_for
from .reproduce import (
    KubeRunner,
    ReproductionBlocked,
    ReproductionResult,
    Runner,
    plan_reproduction,
    record_reproduction,
)

log = logging.getLogger("changemedic.pipeline")


@dataclass
class Snapshot:
    """Raw API objects plus log text, collected once per investigation."""

    pods: list[Any] = field(default_factory=list)
    events: list[Any] = field(default_factory=list)
    deployments: list[Any] = field(default_factory=list)
    logs: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)


Collector = Callable[[str, str, str], Snapshot]


def default_collector(
    namespace: str,
    service: str,
    label_selector: str,
    *,
    probe: object | None = None,
    kubeconfig: str = "",
) -> Snapshot:
    """Collect from the project's cluster (in-cluster, or a named kubeconfig)."""
    core = core_v1(kubeconfig)
    apps = apps_v1(kubeconfig)

    pods = core.list_namespaced_pod(namespace, label_selector=label_selector).items
    # Scoped to the pods in this snapshot: the namespace's event history belongs
    # to every incident that came before this one.
    events = relevant_events(
        core.list_namespaced_event(namespace).items, pods, service
    )
    deployments = apps.list_namespaced_deployment(namespace).items

    logs: dict[str, str] = {}
    for pod in pods[:3]:
        name = pod.metadata.name
        for previous in (False, True):
            try:
                text = core.read_namespaced_pod_log(
                    name, namespace, previous=previous, tail_lines=200
                )
            except Exception:  # noqa: BLE001 - no previous instance / never started
                continue
            if text:
                variant = "previous" if previous else "current"
                logs[f"logs/{name}-{variant}.log"] = text

    # Metrics are collected here, with the pod state already in hand: whether a
    # replay can describe the code depends on whether the pods are actually
    # serving. A metrics failure never fails the collection.
    summary = summarise(pod_inventory(pods), event_digest(events))
    metrics = collect_metrics(
        namespace, service, summary=summary, probe=probe, kubeconfig=kubeconfig
    )

    return Snapshot(
        pods=pods, events=events, deployments=deployments, logs=logs, metrics=metrics
    )


def collector_for(project: Project | None) -> Collector:
    """A collector bound to one project's probe and cluster."""
    probe = probe_for(project)
    kubeconfig = project.kubeconfig if project is not None else ""

    def collect(namespace: str, service: str, selector: str) -> Snapshot:
        return default_collector(
            namespace, service, selector, probe=probe, kubeconfig=kubeconfig
        )

    return collect


def _project_for(db: Session, incident: Incident) -> Project:
    """The project an incident belongs to, registering one if it is new.

    Investigate is the one path every incident goes through, so it is the right
    place to heal a missing registration: a deploy or alert that arrived before
    the project existed still gets a scoped ledger, a policy document and a
    namespace allowlist instead of running against another project's rules.
    """
    project = get_project(db, incident.project_id) if incident.project_id else None
    if project is None:
        project = ensure_for_event(
            db,
            service=incident.service,
            namespace=incident.namespace,
        )
        incident.project_id = project.id
        db.commit()
    return project


def _deployment_view(deployment: Deployment | None) -> dict[str, Any] | None:
    if deployment is None:
        return None
    return {
        "helm_revision": deployment.helm_revision,
        "image": f"{deployment.image_repo}:{deployment.image_tag}"
        + (f"@{deployment.image_digest}" if deployment.image_digest else ""),
        "chart_version": deployment.chart_version,
        "values_hash": deployment.values_hash,
        "commit_sha": deployment.commit_sha,
        "deployed_at": deployment.deployed_at.isoformat() if deployment.deployed_at else "",
    }


def _hypothesis_dicts(hypotheses: list[Hypothesis]) -> list[dict[str, Any]]:
    return [
        {
            "rank": rank,
            "fault_class": h.fault_class,
            "confidence": h.confidence,
            "statement": h.statement,
            "evidence": list(h.evidence),
        }
        for rank, h in enumerate(hypotheses, start=1)
    ]


def investigate(
    db: Session,
    incident: Incident,
    *,
    collector: Collector | None = None,
    capsule_root: Path | None = None,
) -> Incident:
    """Run stages 2-5 for one incident. Never raises for collection failures."""
    project = _project_for(db, incident)
    collect = collector or collector_for(project)

    set_stage(db, incident, 2, "running")
    try:
        snapshot = collect(
            incident.namespace, incident.service, f"app.kubernetes.io/name={incident.service}"
        )
    except Exception as exc:  # noqa: BLE001 - a failed collection is an outcome, not a crash
        set_stage(db, incident, 2, "failed", f"{type(exc).__name__}: {exc}")
        incident.status = "failed"
        db.commit()
        log.warning("incident %s: collection failed: %s", incident.id, exc)
        return incident

    inventory = pod_inventory(snapshot.pods)
    events = event_digest(snapshot.events)
    deployments = deployment_state(snapshot.deployments)
    summary = summarise(inventory, events)
    set_stage(
        db,
        incident,
        2,
        "done",
        f"{summary['pods_total']} pod(s), {len(events)} event(s), "
        f"{summary['restarts_total']} restart(s)",
    )

    current = latest_deployment(db, incident.service, incident.namespace, project.id)
    last_good = last_good_deployment(db, incident.service, incident.namespace, project.id, current=current)
    # A thin CI report (image + revision) is enough to attribute a change but not
    # to reproduce it. Capture the running manifest while we can still see it.
    captured = False
    if current is not None and not (current.manifest_yaml or "").strip():
        manifest, values = capture_live(
            snapshot.deployments,
            incident.service,
            values=deployment_values(current),
        )
        if manifest:
            current.manifest_yaml = manifest
            if not deployment_values(current):
                current.values_json = json.dumps(values)
            db.add(current)
            captured = True
    change_set = build_change_set(
        last_good=last_good,
        current=current,
        last_good_values=deployment_values(last_good),
        current_values=deployment_values(current),
    )
    set_stage(
        db,
        incident,
        3,
        "done",
        f"{change_set.get('change_count', 0)} field(s) changed"
        + (
            f" in {change_set['delta_minutes']} min"
            if change_set.get("delta_minutes") is not None
            else ""
        )
        + (" · live manifest captured for reproduction" if captured else ""),
    )

    from . import logsig

    log_reading = logsig.detect(incident.namespace, incident.service, get_settings())
    hypotheses = correlate(
        summary=summary,
        deployment=deployments,
        events=events,
        change_set=change_set,
        metrics=snapshot.metrics,
        logs=log_reading,
    )
    top = hypotheses[0] if hypotheses else None
    incident.fault_class = top.fault_class if top else None
    incident.confidence = top.confidence if top else None
    db.commit()
    set_stage(
        db,
        incident,
        4,
        "done" if hypotheses else "skipped",
        f"top={top.fault_class} ({top.confidence:.2f})" if top else "no matching rule",
    )

    capsule = build_capsule(
        incident_id=incident.id,
        service=incident.service,
        namespace=incident.namespace,
        severity=incident.severity,
        trigger={
            "source": incident.trigger_source,
            "alert": incident.alert_name,
            "fingerprint": incident.alert_fingerprint,
            "at": incident.created_at.isoformat() if incident.created_at else "",
        },
        deployments={
            "last_good": _deployment_view(last_good),
            "current": _deployment_view(current),
        },
        change_set=change_set,
        hypotheses=_hypothesis_dicts(hypotheses),
        root=capsule_root,
    )
    capsule.write_json("pods.json", inventory)
    capsule.write_json("events.json", events)
    capsule.write_json("deployment.json", deployments)
    capsule.write_json("config/env.json", pod_env(snapshot.pods))
    record_metrics(capsule, snapshot.metrics or {})
    capsule.write_json("summary.json", summary)
    capsule.write_json("changeset.json", change_set)
    capsule.write_json("logs/signatures.json", log_reading)
    capsule.write_json("hypotheses.json", _hypothesis_dicts(hypotheses))
    if captured:
        capsule.write_json(
            "deployment/captured.json",
            {
                "service": incident.service,
                "namespace": incident.namespace,
                "note": CAPTURE_NOTE,
            },
        )
    for relative, text in snapshot.logs.items():
        capsule.write_text(relative, text)
    capsule.write_json(
        "logs/index.json",
        [{"path": path, "lines": len(text.splitlines())} for path, text in snapshot.logs.items()],
    )
    capsule.seal()

    incident.capsule_path = str(capsule.root)
    incident.status = "investigated"
    db.commit()
    ok, problems = capsule.verify()
    set_stage(
        db,
        incident,
        5,
        "done" if ok else "failed",
        f"{len(capsule.list_files())} artefact(s), integrity {'ok' if ok else problems}",
    )
    _write_report(db, incident)
    db.commit()
    log.info(
        "incident %s investigated: fault=%s confidence=%s capsule=%s",
        incident.id,
        incident.fault_class,
        incident.confidence,
        capsule.root,
    )
    return incident


def investigate_incident(incident_id: str, collector: Collector | None = None) -> None:
    """Background entry point: owns its own session."""
    db = SessionLocal()
    try:
        incident = db.get(Incident, incident_id)
        if incident is None:
            log.warning("incident %s disappeared before investigation", incident_id)
            return
        if incident.verified and incident.capsule_path:
            # Re-running a closed case against today's healthy cluster would
            # erase the diagnosis that was proven at the time of the incident.
            log.info(
                "incident %s is resolved and verified; keeping diagnosis %s",
                incident_id, incident.fault_class,
            )
            return
        investigate(db, incident, collector=collector)
    finally:
        db.close()


def _write_report(db: Session, incident: Incident) -> None:
    """Keep ``report.md`` in step with the capsule; it is a view, not a source."""
    if not incident.capsule_path:
        return
    from sqlalchemy import select as _select

    from .models import StageEvent
    from .report import write_report

    rows = db.scalars(
        _select(StageEvent)
        .where(StageEvent.incident_id == incident.id)
        .order_by(StageEvent.stage)
    )
    stages = [
        {"stage": r.stage, "name": r.name, "status": r.status, "detail": r.detail} for r in rows
    ]
    try:
        path = write_report(
            Path(incident.capsule_path),
            stages=stages,
            incident={"status": incident.status, "fault_class": incident.fault_class},
        )
    except Exception as exc:  # noqa: BLE001 - a report failure must not lose an incident
        log.warning("incident %s: report render failed: %s", incident.id, exc)
        return
    incident.report_path = str(path)


def capsule_json(incident: Incident) -> dict[str, Any] | None:
    if not incident.capsule_path:
        return None
    path = Path(incident.capsule_path) / "capsule.json"
    return json.loads(path.read_text()) if path.exists() else None


# One reproduction at a time. The lease lives in the database, so a second API
# replica cannot replay the same incident at the same time.
_REPRO_LEASE = "reproduction"


def reproduce(
    db: Session,
    incident: Incident,
    *,
    runner: Runner | None = None,
) -> Incident:
    """Stage 6: re-create the failing revision in an isolated namespace."""
    repro_holder = worker_lease.new_holder()
    if not worker_lease.acquire(_REPRO_LEASE, repro_holder, ttl_seconds=900):
        set_stage(db, incident, 6, "skipped", "another reproduction is already running")
        return incident

    try:
        set_stage(db, incident, 6, "running")
        project = _project_for(db, incident)
        current = latest_deployment(db, incident.service, incident.namespace, project.id)
        probe = probe_for(project)
        allowed = list(policies_for(db, project).guardrails.allowed_namespaces)
        try:
            plan = plan_reproduction(
                incident=incident,
                current=current,
                allowed_namespaces=allowed,
                probe=probe,
            )
        except ReproductionBlocked as exc:
            set_stage(db, incident, 6, "skipped", "; ".join(exc.reasons))
            log.info("incident %s not reproducible: %s", incident.id, exc)
            return incident

        result: ReproductionResult = (
            runner
            or KubeRunner(settings=get_settings(), kubeconfig=project.kubeconfig)
        ).run(plan)
        _record(db, incident, result)
        return incident
    finally:
        worker_lease.release(_REPRO_LEASE, repro_holder)


def _record(db: Session, incident: Incident, result: ReproductionResult) -> None:
    if incident.capsule_path:
        from pathlib import Path as _Path

        from .collectors.capsule import Capsule

        capsule = Capsule(incident.id, root=_Path(incident.capsule_path).parent)
        record_reproduction(capsule, result)

    if result.confirmed:
        incident.status = "reproduced"
    set_stage(
        db,
        incident,
        6,
        "done" if result.confirmed else "failed",
        result.detail or result.status,
    )
    _write_report(db, incident)
    db.commit()
    log.info(
        "incident %s reproduction %s: %s",
        incident.id,
        result.status,
        result.detail,
    )


def reproduce_incident(incident_id: str, runner: Runner | None = None) -> None:
    """Background entry point: owns its own session."""
    db = SessionLocal()
    try:
        incident = db.get(Incident, incident_id)
        if incident is None:
            log.warning("incident %s disappeared before reproduction", incident_id)
            return
        reproduce(db, incident, runner=runner)
    finally:
        db.close()


_REMEDIATE_LEASE = "remediation"


def remediate(
    db: Session,
    incident: Incident,
    *,
    executor: Any | None = None,
    approved: bool = False,
) -> Incident:
    """Stages 7 and 8: act according to policy, then verify the action."""
    from pathlib import Path as _Path

    from .collectors.capsule import Capsule
    from .remediation import (
        KubeExecutor,
        RemediationBlocked,
        plan_remediation,
        record_action,
        record_remediation,
    )

    settings = get_settings()
    project = _project_for(db, incident)
    policies = policies_for(db, project)
    decision = policies.decide(incident.fault_class, settings.mode, incident.namespace)
    policy = policies.for_fault(incident.fault_class or "")
    current = latest_deployment(db, incident.service, incident.namespace, project.id)
    last_good = last_good_deployment(db, incident.service, incident.namespace, project.id, current=current)

    try:
        plan = plan_remediation(
            incident=incident,
            decision=decision,
            policy=policy,
            current=current,
            last_good=last_good,
            settings=settings,
            checks=checks_for(project),
        )
    except RemediationBlocked as exc:
        set_stage(db, incident, 7, "skipped", "; ".join(exc.reasons))
        log.info("incident %s not remediated: %s", incident.id, exc)
        return incident

    capsule = (
        Capsule(incident.id, root=_Path(incident.capsule_path).parent)
        if incident.capsule_path
        else None
    )

    if decision.requires_approval and not approved:
        incident.status = "awaiting_approval"
        set_stage(
            db,
            incident,
            7,
            "pending",
            f"proposed {plan.action} ({plan.reason}); POST /incidents/{incident.id}/apply to run it",
        )
        if capsule:
            record_remediation(capsule, plan)
        db.commit()
        return incident

    remediation_holder = worker_lease.new_holder()
    if not worker_lease.acquire(_REMEDIATE_LEASE, remediation_holder, ttl_seconds=900):
        set_stage(db, incident, 7, "skipped", "another remediation is already running")
        return incident

    try:
        set_stage(db, incident, 7, "running")
        runner = executor or KubeExecutor(
            settings=settings,
            kubeconfig=project.kubeconfig,
            probe=probe_for(project),
        )
        action = runner.apply(plan)
        record_action(db, incident, plan, action, failing=current, project_id=project.id)
        set_stage(
            db,
            incident,
            7,
            "done" if action.status == "applied" else "failed",
            f"{plan.action} via {action.method}: {action.detail}"[:500],
        )
        if action.status != "applied":
            if capsule:
                record_remediation(capsule, plan, action)
            db.commit()
            return incident

        set_stage(db, incident, 8, "running")
        verification = runner.verify(plan)
        incident.verified = verification.verified
        incident.status = "resolved" if verification.verified else "verification_failed"
        set_stage(
            db,
            incident,
            8,
            "done" if verification.verified else "failed",
            verification.detail[:500],
        )
        if capsule:
            record_remediation(capsule, plan, action, verification)
        _write_report(db, incident)
        db.commit()
        log.info(
            "incident %s remediation %s verified=%s",
            incident.id,
            plan.action,
            verification.verified,
        )
        return incident
    finally:
        worker_lease.release(_REMEDIATE_LEASE, remediation_holder)


def remediate_incident(incident_id: str, *, approved: bool = False) -> None:
    """Background entry point: owns its own session."""
    db = SessionLocal()
    try:
        incident = db.get(Incident, incident_id)
        if incident is None:
            log.warning("incident %s disappeared before remediation", incident_id)
            return
        remediate(db, incident, approved=approved)
    finally:
        db.close()
