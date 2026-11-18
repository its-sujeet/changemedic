"""Project registry API.

Onboarding is the part people get wrong: a monitoring tool that only works after
someone edits a values file is a tool that is never switched on for the second
service. So a project is a first-class object here — create it from the console,
from a script, or implicitly by pointing a deploy at it — and ``/check`` answers
the only question that matters after adding one: *is this actually wired up?*
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_db
from ..ledger import last_good_deployment
from ..models import Incident, Project, ProjectMember
from ..projects import (
    ProjectError,
    checks_for,
    get_project,
    parse_probe,
    policies_for,
    probe_for,
    register,
)
from ..schemas import ProjectCheck, ProjectIn, ProjectOut, ProjectPatch

router = APIRouter(
    prefix="/projects",
    tags=["projects"],
    dependencies=[Depends(auth.get_actor), Depends(auth.csrf_guard)],
)
log = logging.getLogger("changemedic.projects")


def _counts(db: Session, slug: str) -> tuple[int, int]:
    total = db.scalar(select(func.count()).select_from(Incident).where(Incident.project_id == slug))
    open_ = db.scalar(
        select(func.count())
        .select_from(Incident)
        .where(
            Incident.project_id == slug,
            Incident.status.notin_(("resolved", "failed")),
        )
    )
    return int(total or 0), int(open_ or 0)


def _out(db: Session, project: Project) -> ProjectOut:
    total, open_ = _counts(db, project.id)
    last_good = last_good_deployment(db, project.service, project.namespace, project.id)
    spec = probe_for(project)
    try:
        policies = policies_for(db, project)
    except Exception:  # noqa: BLE001 - a broken document is reported, not raised here
        policies = None
    return ProjectOut(
        id=project.id,
        name=project.name,
        environment=project.environment,
        service=project.service,
        namespace=project.namespace,
        kubeconfig=project.kubeconfig,
        probe=spec.as_dict() if spec else None,
        checks=[check.as_dict() for check in checks_for(project)] or None,
        policies=project.policies_json,
        allowed_namespaces=list(policies.guardrails.allowed_namespaces) if policies else [],
        rules=[
            {"fault_class": rule.fault_class, "action": rule.action, "autonomy": rule.autonomy}
            for rule in (policies.policies if policies else ())
        ],
        enabled=project.enabled,
        incident_count=total,
        open_count=open_,
        last_good_revision=last_good.helm_revision if last_good else None,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


@router.get("", response_model=list[ProjectOut])
def list_projects(
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> list[ProjectOut]:
    visible = auth.visible_project_ids(db, actor)
    projects = db.scalars(select(Project).order_by(Project.created_at)).all()
    return [_out(db, project) for project in projects if project.id in visible]


@router.post("", response_model=ProjectOut, status_code=201)
def create_project(
    payload: ProjectIn,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> ProjectOut:
    if payload.slug.strip() and get_project(db, payload.slug) is not None:
        raise HTTPException(status_code=409, detail=f"project '{payload.slug}' already exists")
    try:
        project = register(
            db,
            name=payload.name,
            slug=payload.slug,
            service=payload.service,
            namespace=payload.namespace,
            environment=payload.environment,
            kubeconfig=payload.kubeconfig,
            probe=payload.probe,
            probe_json=payload.probe_json,
            checks=payload.checks,
            checks_json=payload.checks_json,
            policies=payload.policies,
        )
    except ProjectError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not actor.is_admin and actor.id is not None:
        db.add(ProjectMember(user_id=actor.id, project_id=project.id))
        db.commit()
    auth.audit(db, actor, "project.created", project.id, project.service + "/" + project.namespace)
    log.info("project %s registered (%s/%s)", project.id, project.service, project.namespace)
    return _out(db, project)


@router.get("/{slug}", response_model=ProjectOut)
def get_one(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return _out(db, auth.assert_project(db, actor, slug))


@router.patch("/{slug}", response_model=ProjectOut)
def patch_project(
    slug: str,
    payload: ProjectPatch,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> ProjectOut:
    project = auth.assert_project(db, actor, slug)

    if payload.name is not None:
        project.name = payload.name.strip() or project.service
    if payload.environment is not None:
        project.environment = payload.environment.strip() or project.environment
    if payload.kubeconfig is not None:
        project.kubeconfig = payload.kubeconfig.strip()
    if payload.policies is not None:
        from ..projects import parse_policy_text, seed_policies

        # An empty document does not mean "inherit the reference file" — that is
        # how a project silently gains whatever guardrails another file has
        # today. It means "re-seed the reference rules, scoped to this project".
        text = payload.policies if payload.policies.strip() else seed_policies(project.namespace)
        try:
            parse_policy_text(text)
        except ProjectError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        project.policies_json = text

    if "probe" in payload.model_fields_set or "probe_json" in payload.model_fields_set:
        if payload.probe_json is not None and payload.probe_json.strip():
            try:
                document: object | None = json.loads(payload.probe_json)
            except json.JSONDecodeError as exc:
                raise HTTPException(
                    status_code=422, detail=f"probe is not valid JSON: {exc}"
                ) from exc
        else:
            document = payload.probe
        if document is None:
            # Explicitly turning traffic measurement off: the check reports the
            # hole, and investigations record it instead of replaying a guess.
            project.probe_json = ""
        else:
            try:
                project.probe_json = json.dumps(parse_probe(document).as_dict())
            except ProjectError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "checks" in payload.model_fields_set or "checks_json" in payload.model_fields_set:
        from ..regression import CheckError, parse_checks, parse_checks_text

        try:
            if payload.checks_json is not None and payload.checks_json.strip():
                suite = parse_checks_text(payload.checks_json)
            elif payload.checks is not None:
                suite = parse_checks(payload.checks)
            else:
                # Explicitly clearing the suite: stage 8 will say "no regression
                # checks configured" instead of inheriting an older contract.
                suite = []
        except CheckError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        project.checks_json = json.dumps([check.as_dict() for check in suite]) if suite else ""
    if payload.enabled is not None:
        project.enabled = payload.enabled

    db.add(project)
    db.commit()
    db.refresh(project)
    auth.audit(db, actor, "project.updated", slug)
    return _out(db, project)


@router.delete("/{slug}", status_code=204, response_model=None)
def delete_project(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
):
    project = auth.assert_project(db, actor, slug)
    total, _ = _counts(db, project.id)
    if total:
        # Deleting would orphan the incidents and their capsules; disabling stops
        # new work without destroying the record.
        raise HTTPException(
            status_code=409,
            detail=f"project has {total} incident(s); disable it instead (PATCH enabled=false)",
        )
    db.delete(project)
    db.commit()
    auth.audit(db, actor, "project.deleted", slug)


# -- onboarding check ---------------------------------------------------------


def _cluster_checks(project: Project) -> list[dict]:
    """Read-only checks against the project's cluster and namespace."""
    checks: list[dict] = []
    try:
        from kubernetes import client

        from ..kube import api_client
    except Exception as exc:  # pragma: no cover - dependency is pinned
        return [{"name": "kubernetes client", "ok": False, "detail": str(exc)}]

    try:
        api = api_client(project.kubeconfig)
        checks.append(
            {
                "name": "credentials",
                "ok": True,
                "detail": project.kubeconfig or "in-cluster / default kubeconfig",
            }
        )
    except Exception as exc:  # noqa: BLE001 - report, do not raise
        return checks + [{"name": "credentials", "ok": False, "detail": str(exc)}]

    core = client.CoreV1Api(api)
    apps = client.AppsV1Api(api)
    try:
        core.read_namespace(project.namespace)
        checks.append({"name": "namespace", "ok": True, "detail": project.namespace})
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "namespace", "ok": False, "detail": f"{project.namespace}: {exc}"})
        return checks

    try:
        pods = core.list_namespaced_pod(
            project.namespace, label_selector=f"app.kubernetes.io/name={project.service}"
        ).items
        ready = sum(
            1
            for pod in pods
            if pod.status
            and all(cs.ready for cs in (pod.status.container_statuses or []))
            and pod.status.container_statuses
        )
        checks.append(
            {
                "name": "pods",
                "ok": bool(pods),
                "detail": f"{ready}/{len(pods)} ready"
                if pods
                else f"no pods with app.kubernetes.io/name={project.service}",
            }
        )
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "pods", "ok": False, "detail": str(exc)})

    try:
        deployment = apps.read_namespaced_deployment(project.service, project.namespace)
        checks.append(
            {
                "name": "deployment",
                "ok": True,
                "detail": (
                    f"image {deployment.spec.template.spec.containers[0].image}"
                    f", {deployment.status.ready_replicas or 0}/{deployment.spec.replicas or 1} ready"
                ),
            }
        )
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "deployment", "ok": False, "detail": f"{project.service}: {exc}"})

    return checks


@router.get("/{slug}/check", response_model=ProjectCheck)
def check_project(
    slug: str,
    actor: auth.Actor = Depends(auth.get_actor),
    db: Session = Depends(get_db),
) -> ProjectCheck:
    """Would an incident for this project actually work end to end?"""
    project = auth.assert_project(db, actor, slug)

    checks: list[dict] = []

    spec = probe_for(project)
    checks.append(
        {
            "name": "probe",
            "ok": spec is not None,
            "detail": spec.describe()
            if spec
            else "no probe configured — traffic measurements will be unavailable",
        }
    )

    try:
        policies = policies_for(db, project)
        allowed = project.namespace in policies.guardrails.allowed_namespaces
        checks.append(
            {
                "name": "policy",
                "ok": allowed,
                "detail": (
                    f"{len(policies.policies)} rule(s), namespace "
                    + ("allowed" if allowed else "NOT in allowed_namespaces")
                ),
            }
        )
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "policy", "ok": False, "detail": str(exc)})

    last_good = last_good_deployment(db, project.service, project.namespace, project.id)
    checks.append(
        {
            "name": "ledger",
            "ok": last_good is not None,
            "detail": (
                f"last good revision {last_good.helm_revision}"
                if last_good
                else "no deploys reported yet — rollback has no target"
            ),
        }
    )

    checks.extend(_cluster_checks(project))
    return ProjectCheck(ok=all(check["ok"] for check in checks), checks=checks)
