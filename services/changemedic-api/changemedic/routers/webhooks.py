"""Inbound event surface: CI/CD deployments and Alertmanager alerts.

Both webhooks resolve a *project* before they write anything. That resolution is
what makes multi-project work without a second configuration surface:

  * a deploy/alert may name a project explicitly (``project`` slug or label),
  * otherwise the ``(service, namespace)`` pair is matched against the registry,
  * otherwise the project is registered on the spot.

The last rule is the onboarding story: point CI at ChangeMedic for a service
nobody has declared, and the first deploy creates its project, its ledger scope
and its namespace-scoped policy. Nothing is silently attached to the bootstrap
project — that would put one team's incident in another team's ledger.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .. import github
from ..config import get_settings
from ..db import get_db
from ..incidents import create_incident, find_recent_by_fingerprint
from ..ledger import record_deployment
from ..pipeline import investigate_incident
from ..projects import ProjectError, ensure_for_event, get_project
from ..schemas import AlertmanagerPayload, DeployEvent, DeploymentOut
from ..telemetry import DEPLOYMENTS, INCIDENTS, WEBHOOKS

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
log = logging.getLogger("changemedic.webhooks")


@router.post("/deploy", response_model=DeploymentOut, status_code=status.HTTP_201_CREATED)
def deploy(event: DeployEvent, db: Session = Depends(get_db)) -> DeploymentOut:
    if event.project.strip():
        project = get_project(db, event.project)
        if project is None:
            raise HTTPException(
                status_code=404, detail=f"project '{event.project}' is not registered"
            )
    else:
        try:
            project = ensure_for_event(
                db,
                service=event.service,
                namespace=event.namespace,
                environment=event.environment,
            )
        except ProjectError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    deployment = record_deployment(db, event, project_id=project.id)
    log.info(
        "deploy project=%s service=%s ns=%s image=%s rev=%s commit=%s",
        project.id,
        deployment.service,
        deployment.namespace,
        f"{deployment.image_repo}:{deployment.image_tag}",
        deployment.helm_revision,
        deployment.commit_sha[:8],
    )
    DEPLOYMENTS.labels(project.id, deployment.status).inc()
    WEBHOOKS.labels("deploy", "ok").inc()
    return DeploymentOut.model_validate(deployment)


@router.post("/alertmanager")
def alertmanager(
    payload: AlertmanagerPayload,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    created: list[str] = []
    deduped: list[str] = []

    for alert in payload.alerts:
        if alert.status != "firing":
            continue
        fingerprint = alert.fingerprint or alert.labels.get("alertname", "")
        existing = find_recent_by_fingerprint(db, fingerprint)
        if existing is not None:
            deduped.append(existing.id)
            continue

        service = alert.labels.get("service", settings.watched_service)
        namespace = alert.labels.get("namespace", settings.watched_namespace)
        slug = alert.labels.get("project", "")
        if slug.strip():
            project = get_project(db, slug)
            if project is None:
                raise HTTPException(
                    status_code=404, detail=f"project '{slug}' is not registered"
                )
        else:
            project = ensure_for_event(
                db, service=service, namespace=namespace
            )

        alert_name = alert.labels.get("alertname", "Alert")
        summary = alert.annotations.get("summary") or alert.annotations.get("description") or ""
        incident = create_incident(
            db,
            project_id=project.id,
            service=project.service,
            namespace=project.namespace,
            title=summary or alert_name,
            severity=alert.labels.get("severity", "warning"),
            trigger_source="alertmanager",
            alert_name=alert_name,
            alert_fingerprint=fingerprint,
        )
        created.append(incident.id)
        INCIDENTS.labels(project.id, alert.labels.get("severity", "warning"), "alertmanager").inc()
        background.add_task(investigate_incident, incident.id)
        log.info(
            "incident %s created from alert %s (project %s)",
            incident.id,
            alert_name,
            project.id,
        )

    WEBHOOKS.labels("alertmanager", "created").inc(len(created))
    WEBHOOKS.labels("alertmanager", "deduped").inc(len(deduped))
    return {"created": created, "deduped": deduped, "firing": len(payload.alerts)}


@router.post("/github")
async def github_push(request: Request, db: Session = Depends(get_db)) -> dict:
    """A push from a connected repository.

    Two jobs, in this order: record the commit against the project (so the next
    incident can say which commit preceded it), then — if the connection carries
    a token and a workflow — ask GitHub to deploy it. ChangeMedic does not deploy
    on its own; it starts the pipeline the team already trusts.

    The signature is checked against the connection's secret (or
    ``CM_GITHUB_SECRET``). A repository nobody connected is accepted and ignored:
    GitHub sends every event a webhook is subscribed to, and answering 404 would
    only make its delivery log noisy.
    """
    raw = await request.body()
    if len(raw) > 1_000_000:
        # A push payload is a few KB. Anything this large is not GitHub (or is a
        # repository with a very unusual commit); refuse before parsing it.
        raise HTTPException(status_code=413, detail="body is larger than 1 MB")
    event = request.headers.get("x-github-event", "")
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="body is not JSON") from None

    try:
        repo = github.normalise_repo((payload.get("repository") or {}).get("full_name") or "")
    except github.GitHubError:
        # A signed-looking body with no repository is not a push: answering 400
        # puts it in GitHub's delivery log as a failure, which is where the
        # person who configured the webhook will look.
        raise HTTPException(
            status_code=400, detail="body has no repository.full_name (is this a push payload?)"
        ) from None

    connections = github.connections_for_repo(db, repo)
    if not connections:
        log.info("github push for %s ignored: no project connected", repo)
        WEBHOOKS.labels("github", "ignored").inc()
        return {"repo": repo, "ignored": "no project is connected to this repository"}

    header = request.headers.get("x-hub-signature-256")
    verified = [c for c in connections if github.verify_signature(github.secret_for(c), raw, header)]
    if not verified:
        log.warning("github push for %s rejected: signature mismatch", repo)
        raise HTTPException(status_code=401, detail="X-Hub-Signature-256 does not match")

    if event == "ping":
        return {"repo": repo, "pong": True, "projects": [c.project_id for c in verified]}

    ref = payload.get("ref") or ""
    received: list[str] = []
    dispatched: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []

    for conn in verified:
        if event != "push":
            skipped.append(f"{conn.project_id}: event {event!r} is not handled")
            continue
        if ref and ref != f"refs/heads/{conn.branch}":
            skipped.append(f"{conn.project_id}: {ref} is not refs/heads/{conn.branch}")
            continue
        commit = github.record_push(db, conn.project_id, payload)
        if commit is None:
            skipped.append(f"{conn.project_id}: push carried no head commit")
            continue
        received.append(conn.project_id)
        if not conn.dispatch or not conn.workflow:
            continue
        if not conn.token:
            # Documented mode: the commit is evidence, and the team's own CI
            # deploys it. Saying so beats reporting a failure that is a choice.
            skipped.append(f"{conn.project_id}: no token stored, so no workflow was started")
            continue
        ok, detail = github.dispatch(conn, conn.branch)
        if ok:
            dispatched.append(f"{conn.project_id}: {detail}")
        else:
            errors.append(f"{conn.project_id}: {detail}")

    log.info(
        "github push %s %s received=%s dispatched=%s skipped=%s",
        repo,
        (payload.get("head_commit") or {}).get("id", "")[:8],
        received,
        dispatched,
        skipped,
    )
    WEBHOOKS.labels("github", "received").inc(len(received))
    WEBHOOKS.labels("github", "error").inc(len(errors))
    return {
        "repo": repo,
        "ref": ref,
        "received": received,
        "dispatched": dispatched,
        "skipped": skipped,
        "errors": errors,
    }
