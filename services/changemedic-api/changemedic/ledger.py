"""Deployment ledger.

Rules:
  * A newly reported deployment is a *candidate* (``status="deployed"``).
  * The deployment it supersedes is assumed to have been healthy until now, so
    it becomes ``status="healthy"`` and ``is_last_good=True``.
  * A deployment reported with ``status="failed"`` never becomes last-good.
  * A deployment reported with ``status="restored"`` is a rollback performed
    outside this control plane (``scripts/heal.sh``): the release it replaced is
    marked ``failed`` and the report itself is healthy and last-good.
  * ``last_good`` is used as the reproduction and rollback target.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Deployment
from .schemas import DeployEvent


def parse_image(image: str) -> tuple[str, str, str]:
    """Return (repository, tag, digest) from a docker reference."""
    image = image.strip()
    if "@" in image:
        repo, digest = image.split("@", 1)
        tag = repo.rsplit(":", 1)[1] if repo.count(":") == 1 else "digest"
        return repo, tag, digest
    # registry:port/repo has a colon that is not a tag separator
    head, sep, tail = image.rpartition(":")
    if sep and "/" not in tail:
        return head, tail, ""
    return image, "latest", ""


def _scoped(stmt, project_id: str | None):
    """Add the project filter, when a project is named.

    ``None`` keeps the old unscoped behaviour the tests and one-project installs
    use; an id (including ``""`` for "unassigned") scopes to exactly that ledger.
    """
    return stmt if project_id is None else stmt.where(Deployment.project_id == project_id)


def latest_deployment(
    db: Session, service: str, namespace: str, project_id: str | None = None
) -> Deployment | None:
    stmt = _scoped(
        select(Deployment)
        .where(Deployment.service == service, Deployment.namespace == namespace)
        .order_by(Deployment.deployed_at.desc(), Deployment.id.desc())
        .limit(1),
        project_id,
    )
    return db.scalars(stmt).first()


def last_good_deployment(
    db: Session,
    service: str,
    namespace: str,
    project_id: str | None = None,
    current: Deployment | None = None,
) -> Deployment | None:
    """The newest healthy row that would actually change what is running.

    Repeated reports can leave healthy rows with the same values hash as the
    failing release (a rollback to such a revision changes nothing). When a
    current row is supplied, skip those no-op candidates.
    """
    stmt = _scoped(
        select(Deployment)
        .where(
            Deployment.service == service,
            Deployment.namespace == namespace,
            Deployment.is_last_good.is_(True),
        )
        .order_by(Deployment.deployed_at.desc(), Deployment.id.desc())
        .limit(50),
        project_id,
    )
    rows = list(db.scalars(stmt).all())
    if current is not None:
        def same_release(row: Deployment) -> bool:
            if row.image_tag != current.image_tag:
                return False
            if row.values_hash or current.values_hash:
                return row.values_hash == current.values_hash
            return row.values_json == current.values_json

        rows = [row for row in rows if not same_release(row)]
    return rows[0] if rows else None


def record_deployment(
    db: Session, event: DeployEvent, *, project_id: str = ""
) -> Deployment:
    repo, tag, digest = parse_image(event.image)

    restored = event.status == "restored"
    previous = latest_deployment(db, event.service, event.namespace, project_id)
    if previous is not None and previous.status in ("deployed", "candidate"):
        if restored:
            # The release this rollback replaced never worked. Without this the
            # next incident rolls back to the broken revision, because "the
            # newest row is the previous release" is the promotion rule.
            previous.status = "failed"
            previous.is_last_good = False
        else:
            previous.status = "healthy"
            previous.is_last_good = True
        db.add(previous)

    deployment = Deployment(
        project_id=project_id,
        service=event.service,
        namespace=event.namespace,
        environment=event.environment,
        helm_revision=event.helm_revision,
        chart_version=event.chart_version,
        image_repo=repo,
        image_tag=tag,
        image_digest=digest,
        values_hash=event.values_hash,
        values_json=json.dumps(event.values or {}, default=str),
        manifest_yaml=event.manifest or "",
        commit_sha=event.commit_sha,
        deployed_by=event.deployed_by,
        status=("failed" if event.status == "failed" else "healthy" if restored else "deployed"),
        # A restore is known to work: it is the revision the operator went back
        # to, so it becomes the rollback target immediately.
        is_last_good=restored,
    )
    db.add(deployment)
    db.commit()
    db.refresh(deployment)
    return deployment


def deployment_values(deployment: Deployment | None) -> dict[str, Any]:
    """Rendered values captured for a deployment (empty when unknown)."""
    raw = getattr(deployment, "values_json", "") if deployment is not None else ""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
