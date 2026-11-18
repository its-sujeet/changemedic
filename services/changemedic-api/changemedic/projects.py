"""Project registry.

A *project* is one deployed service in one namespace: the unit an alert belongs
to, the unit the deployment ledger is scoped to, and the unit policy is written
for. Before this existed the service and namespace were two settings on the
process, which meant one install could only ever look after one workload.

Everything else already hung off ``(service, namespace)`` — the ledger queries,
the collector, the reproduction namespace, the policy guardrails. A project is
that pair plus the three things a second system needs to be safe to add:

  * ``kubeconfig``  — which cluster it lives in (empty: in-cluster / $KUBECONFIG)
  * ``probe_json``  — how to generate traffic against *this* service, instead of
                      assuming every service has a ``POST /charge``
  * ``policies_json`` — its own policy document, so adding a project cannot
                      widen another project's guardrails

Projects are created explicitly (``POST /projects``) or implicitly when a deploy
or an alert arrives for a service nobody registered yet; the second path is what
makes "point your CI at it and it starts monitoring" true.
"""

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Deployment, Incident, Project
from .policies import PolicyError, PolicySet, load_policies, parse_policies
from .regression import Check, CheckError, parse_checks_text


class ProjectError(ValueError):
    """A project definition that cannot be used, with the reason spelled out."""


# -- probe --------------------------------------------------------------------

@dataclass(frozen=True)
class ProbeSpec:
    """How to make traffic fail or succeed against one service.

    ``expect_status_below`` is the definition of a failed request: anything at or
    above it counts as an error, plus transport errors. The default — 400 — means
    "a 5xx is the fault, a 4xx is my probe being wrong", which is the useful
    default: a misconfigured probe looks like an error, not like a healthy app.
    """

    method: str = "GET"
    path: str = "/healthz"
    headers: dict[str, str] = field(default_factory=dict)
    body: Any = None
    expect_status_below: int = 400
    requests: int = 20

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "path": self.path,
            "headers": dict(self.headers),
            "body": self.body,
            "expect_status_below": self.expect_status_below,
            "requests": self.requests,
        }

    def describe(self) -> str:
        return f"{self.method} {self.path} × {self.requests} (error ≥ {self.expect_status_below})"


# The demo workload's probe. Only used for the project bootstrapped from
# CM_WATCHED_SERVICE/CM_WATCHED_NAMESPACE, which is by definition the demo.
DEMO_PROBE: dict[str, Any] = {
    "method": "POST",
    "path": "/charge",
    "headers": {"content-type": "application/json"},
    "body": {"amount": 5000},
    "expect_status_below": 400,
    "requests": 20,
}

_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}


def parse_probe(document: dict[str, Any] | None) -> ProbeSpec:
    document = document or {}
    if not isinstance(document, dict):
        raise ProjectError("probe must be a mapping")

    method = str(document.get("method", "GET")).upper()
    if method not in _METHODS:
        raise ProjectError(f"probe.method must be one of {sorted(_METHODS)}, got {method!r}")

    path = str(document.get("path", "/healthz"))
    if not path.startswith("/"):
        raise ProjectError("probe.path must start with '/'")

    headers = document.get("headers") or {}
    if not isinstance(headers, dict):
        raise ProjectError("probe.headers must be a mapping")

    expect = int(document.get("expect_status_below", 400))
    if not 100 <= expect <= 600:
        raise ProjectError("probe.expect_status_below must be between 100 and 600")

    requests = int(document.get("requests", 20))
    if not 1 <= requests <= 200:
        raise ProjectError("probe.requests must be between 1 and 200")

    body = document.get("body")
    if isinstance(body, str):
        # The replay sends `json=body`. A probe written with `--data
        # '{"amount":1}' would therefore arrive as a JSON *string* and the
        # service would answer 422 — a broken measurement that looks like a
        # broken service. A string that parses as JSON is that JSON.
        with contextlib.suppress(json.JSONDecodeError):
            body = json.loads(body)

    return ProbeSpec(
        method=method,
        path=path,
        headers={str(k): str(v) for k, v in headers.items()},
        body=body,
        expect_status_below=expect,
        requests=requests,
    )


def probe_for(project: Project | None) -> ProbeSpec | None:
    """The project's probe, or None when it has none configured.

    None matters: a project without a probe must not silently inherit
    ``POST /charge``, or every investigation of that project would report a
    100% error rate that belongs to the probe, not to the service.
    """
    if project is None or not project.probe_json.strip():
        return None
    try:
        document = json.loads(project.probe_json)
    except json.JSONDecodeError:
        return None
    try:
        return parse_probe(document)
    except ProjectError:
        return None


def checks_for(project: Project | None) -> list[Check]:
    """The project's regression suite, or an empty list when none is declared.

    An empty suite is not "everything passed"; stage 8 reports the hole.
    """
    if project is None or not (project.checks_json or "").strip():
        return []
    try:
        return parse_checks_text(project.checks_json)
    except CheckError:
        return []


# -- naming -------------------------------------------------------------------

def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return slug[:64] or "project"


def _unique_slug(db: Session, base: str) -> str:
    slug = base
    n = 2
    while db.get(Project, slug) is not None:
        suffix = f"-{n}"
        slug = base[: 64 - len(suffix)] + suffix
        n += 1
    return slug


# -- policies -----------------------------------------------------------------

def _default_policy_document(namespace: str) -> dict[str, Any]:
    """Copy the reference rules, scoped to this project's namespace.

    Copying rather than referencing is deliberate: a project that inherits a
    shared file would silently gain whatever guardrails a later edit adds.
    """
    from pathlib import Path

    candidate = get_settings().policies_path
    if not candidate.exists():
        candidate = Path("deploy/policies.yaml")
    if candidate.exists():
        document = yaml.safe_load(candidate.read_text()) or {}
    else:
        document = {"version": 1, "guardrails": {}, "policies": []}
    document = json.loads(json.dumps(document))  # plain copy, no shared refs
    guardrails = document.setdefault("guardrails", {})
    guardrails["allowed_namespaces"] = [namespace]
    return document


def seed_policies(namespace: str) -> str:
    """YAML text for a new project, guardrails scoped to its namespace."""
    return yaml.safe_dump(_default_policy_document(namespace), sort_keys=False)


def parse_policy_text(text: str) -> dict[str, Any]:
    """Validate a policy document, and return it as a mapping."""
    try:
        document = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as exc:  # pragma: no cover - message passthrough
        raise ProjectError(f"policies are not valid YAML: {exc}") from exc
    if not isinstance(document, dict):
        raise ProjectError("policies must be a mapping")
    try:
        parse_policies(document)
    except PolicyError as exc:
        raise ProjectError(str(exc)) from exc
    return document


def policies_for(db: Session, project: Project | None) -> PolicySet:
    """The policy document that applies to one project."""
    if project is not None and project.policies_json.strip():
        try:
            return parse_policies(parse_policy_text(project.policies_json))
        except ProjectError:
            # A project with an unparseable document must not fall back to
            # another project's rules: refuse to act, with the reason visible.
            return parse_policies({"guardrails": {"allowed_namespaces": []}, "policies": []})
    return load_policies()


# -- registry -----------------------------------------------------------------


def adopt_unassigned(db: Session, project: Project) -> int:
    """Move ledger rows recorded before projects existed into this project.

    An older database has deployments with ``project_id=""``. Creating the
    project that describes them must not hide that history — the change set is
    the whole product, and "no deployments reported yet" after an upgrade would
    be a lie. Only rows for *this* service and namespace are adopted, and only
    rows nobody has claimed.
    """
    moved = 0
    for model in (Deployment, Incident):
        result = db.execute(
            update(model)
            .where(
                model.service == project.service,
                model.namespace == project.namespace,
                model.project_id == "",
            )
            .values(project_id=project.id)
        )
        moved += int(result.rowcount or 0)
    db.commit()
    return moved


def ensure_default_project(db: Session) -> Project:
    """The project implied by CM_WATCHED_SERVICE / CM_WATCHED_NAMESPACE.

    Created on demand so a single-project install behaves exactly as it did
    before projects existed, including the demo's ``POST /charge`` probe.
    """
    settings = get_settings()
    service = settings.watched_service
    namespace = settings.watched_namespace
    existing = db.scalars(
        select(Project).where(Project.service == service, Project.namespace == namespace)
    ).first()
    if existing is not None:
        return existing

    base = slugify(f"{service}-{namespace}")
    project = Project(
        id=_unique_slug(db, base),
        name=f"{service} ({namespace})",
        environment="staging",
        service=service,
        namespace=namespace,
        probe_json=json.dumps(DEMO_PROBE),
        policies_json=seed_policies(namespace),
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    adopt_unassigned(db, project)
    return project


def get_project(db: Session, slug: str) -> Project | None:
    return db.get(Project, slug.strip())


def resolve(
    db: Session,
    *,
    slug: str = "",
    service: str = "",
    namespace: str = "",
) -> Project | None:
    """Find the project an event belongs to.

    A named project wins. Otherwise the (service, namespace) pair is matched
    against registered projects, and the default project is used when the event
    describes it. Anything else returns None — the caller decides whether that
    means "register it" or "record it unassigned".
    """
    if slug.strip():
        return get_project(db, slug)
    if service and namespace:
        match = db.scalars(
            select(Project).where(
                Project.service == service, Project.namespace == namespace
            )
        ).first()
        if match is not None:
            return match
    # No match: the caller decides whether that means "register it" (see
    # ``ensure_for_event``) or "record it unassigned". Silently attaching an
    # unknown pair to the bootstrap project would put one team's incident in
    # another project's ledger.
    return None


def register(
    db: Session,
    *,
    name: str,
    service: str,
    namespace: str,
    environment: str = "staging",
    slug: str = "",
    kubeconfig: str = "",
    probe: dict[str, Any] | None = None,
    probe_json: str = "",
    checks: list[dict[str, Any]] | None = None,
    checks_json: str = "",
    policies: str = "",
) -> Project:
    """Register a project, refusing definitions that could not work."""
    service = service.strip()
    namespace = namespace.strip()
    if not service or not namespace:
        raise ProjectError("service and namespace are required")

    if probe_json.strip():
        try:
            probe_document = json.loads(probe_json)
        except json.JSONDecodeError as exc:
            raise ProjectError(f"probe is not valid JSON: {exc}") from exc
        probe_document = parse_probe(probe_document).as_dict()
    elif probe is not None:
        probe_document = parse_probe(probe).as_dict()
    else:
        # No probe was described. Registering one anyway would mean every
        # investigation of this project reports a 100% error rate belonging to
        # our guess, so the project starts with traffic measurements switched
        # off and `/projects/{id}/check` says so.
        probe_document = None

    if checks_json.strip():
        try:
            checks_document = [
                check.as_dict() for check in parse_checks_text(checks_json)
            ]
        except CheckError as exc:
            raise ProjectError(str(exc)) from exc
    elif checks:
        try:
            checks_document = [
                check.as_dict() for check in parse_checks_text(json.dumps(checks))
            ]
        except CheckError as exc:
            raise ProjectError(str(exc)) from exc
    else:
        checks_document = []

    policies_text = policies.strip() or seed_policies(namespace)
    parse_policy_text(policies_text)

    base = slugify(slug or f"{service}-{namespace}")
    project = Project(
        id=_unique_slug(db, base),
        name=name.strip() or service,
        environment=environment.strip() or "staging",
        service=service,
        namespace=namespace,
        kubeconfig=kubeconfig.strip(),
        probe_json=json.dumps(probe_document) if probe_document else "",
        checks_json=json.dumps(checks_document) if checks_document else "",
        policies_json=policies_text,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    adopt_unassigned(db, project)
    return project


def ensure_for_event(db: Session, *, service: str, namespace: str, environment: str = "") -> Project:
    """Register a project for an event nobody has declared yet.

    This is what makes onboarding optional: the first deploy reported for a
    service creates its project, with the reference rules scoped to its
    namespace and no probe (probe measurements are off until someone says how
    to generate traffic, rather than guessing).
    """
    existing = resolve(db, service=service, namespace=namespace)
    if existing is not None:
        return existing

    settings = get_settings()
    if service == settings.watched_service and namespace == settings.watched_namespace:
        # The workload this install was configured for: keep the demo probe so a
        # single-project install behaves exactly as it did before projects.
        return ensure_default_project(db)

    return register(
        db,
        name=f"{service} ({namespace})",
        service=service,
        namespace=namespace,
        environment=environment or "staging",
    )


# -- replay -------------------------------------------------------------------

def replay_for(probe: ProbeSpec | None, *, requests: int | None = None) -> dict[str, Any] | None:
    """The reproduction/verification replay implied by a probe (None: no replay).

    Stage 2, 6 and 8 all read this, so "fault present" and "fault gone" are the
    same request against the same endpoint with the same error boundary.
    """
    if probe is None:
        return None
    body = probe.body
    amount: float | None = None
    if isinstance(body, dict):
        raw = body.get("amount")
        if isinstance(raw, int | float):
            amount = float(raw)
    return {
        "method": probe.method,
        "path": probe.path,
        "headers": dict(probe.headers),
        "body": body,
        "requests": probe.requests if requests is None else requests,
        "expect_status_below": probe.expect_status_below,
        "amount": amount,
    }
