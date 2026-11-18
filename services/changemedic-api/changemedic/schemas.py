"""Request/response contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# --- deployment webhook -------------------------------------------------------


class DeployEvent(BaseModel):
    # Project slug. Empty means "resolve by service+namespace, else register".
    project: str = ""
    service: str = "payments-api"
    namespace: str = "demo"
    environment: str = "staging"
    image: str = Field(description="repo:tag or repo@sha256:digest")
    commit_sha: str = ""
    helm_revision: int | None = None
    chart_version: str = ""
    values_hash: str = ""
    # Rendered values from `helm get values -o json`, so the change set can be
    # computed later without asking the cluster what it used to be.
    values: dict[str, Any] | None = None
    # Rendered manifests from `helm get manifest`, kept for reproduction.
    manifest: str = ""
    deployed_by: str = ""
    status: str = "deployed"


class DeploymentOut(BaseModel):
    id: int
    project_id: str = ""
    service: str
    namespace: str
    environment: str
    helm_revision: int | None
    image_repo: str
    image_tag: str
    image_digest: str
    chart_version: str
    values_hash: str
    commit_sha: str
    deployed_by: str
    status: str
    is_last_good: bool
    deployed_at: datetime

    model_config = {"from_attributes": True}


# --- Alertmanager webhook -----------------------------------------------------


class AlertmanagerAlert(BaseModel):
    status: str = "firing"
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: str = ""
    endsAt: str = ""
    fingerprint: str = ""
    generatorURL: str = ""


class AlertmanagerPayload(BaseModel):
    version: str = "4"
    status: str = "firing"
    receiver: str = ""
    alerts: list[AlertmanagerAlert] = Field(default_factory=list)
    groupLabels: dict[str, str] = Field(default_factory=dict)
    commonLabels: dict[str, str] = Field(default_factory=dict)
    commonAnnotations: dict[str, str] = Field(default_factory=dict)
    externalURL: str = ""


# --- incidents ----------------------------------------------------------------


class IncidentCreate(BaseModel):
    project: str = ""
    service: str = "payments-api"
    namespace: str = "demo"
    title: str = ""
    severity: str = "warning"
    trigger_source: str = "manual"


class StageOut(BaseModel):
    stage: int
    name: str
    status: str
    detail: str
    started_at: datetime | None
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class IncidentOut(BaseModel):
    id: str
    project_id: str = ""
    service: str
    namespace: str
    severity: str
    status: str
    title: str
    fault_class: str | None
    confidence: float | None
    trigger_source: str
    alert_name: str
    verified: bool
    capsule_path: str = ""
    report_path: str = ""
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class IncidentDetail(IncidentOut):
    stages: list[StageOut] = Field(default_factory=list)
    last_good: DeploymentOut | None = None
    current: DeploymentOut | None = None
    capsule: dict[str, Any] | None = None


# --- projects -----------------------------------------------------------------


class ProjectIn(BaseModel):
    """A project as a user defines it.

    ``probe`` and ``probe_json`` are the same thing in two shapes: send a mapping
    from the console, or a JSON string from a script. ``policies`` is a YAML/JSON
    document; empty means "seed from the reference rules, scoped to this
    namespace".
    """

    name: str = ""
    slug: str = ""
    service: str
    namespace: str
    environment: str = "staging"
    kubeconfig: str = ""
    probe: dict[str, Any] | None = None
    probe_json: str = ""
    # Stage 8 replays these after a remediation. Omitted means "no regression
    # suite", and the stage says so rather than claiming a pass.
    checks: list[dict[str, Any]] | None = None
    checks_json: str = ""
    policies: str = ""


class ProjectPatch(BaseModel):
    name: str | None = None
    environment: str | None = None
    kubeconfig: str | None = None
    probe: dict[str, Any] | None = None
    probe_json: str | None = None
    checks: list[dict[str, Any]] | None = None
    checks_json: str | None = None
    policies: str | None = None
    enabled: bool | None = None


class ProjectOut(BaseModel):
    id: str
    name: str
    environment: str
    service: str
    namespace: str
    kubeconfig: str
    probe: dict[str, Any] | None = None
    checks: list[dict[str, Any]] | None = None
    policies: str = ""
    # Parsed view of ``policies`` so the console does not have to ship a YAML
    # parser: the rule list and the namespace allowlist are what a reviewer
    # checks, and they come from the same PolicySet the decision uses.
    allowed_namespaces: list[str] = Field(default_factory=list)
    rules: list[dict[str, Any]] = Field(default_factory=list)
    enabled: bool
    incident_count: int = 0
    open_count: int = 0
    last_good_revision: int | None = None
    created_at: datetime
    updated_at: datetime


class ProjectCheck(BaseModel):
    ok: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)


# --- access control -----------------------------------------------------------


class LoginIn(BaseModel):
    email: str
    password: str


class SignupIn(BaseModel):
    token: str
    email: str
    password: str


class InviteIn(BaseModel):
    email: str
    role: str = "client"
    project_ids: list[str] = Field(default_factory=list)
    ttl_hours: int = 168


class UserOut(BaseModel):
    id: int
    email: str
    role: str
    is_active: bool
    projects: list[str] = Field(default_factory=list)


class InviteOut(BaseModel):
    token: str
    email: str
    role: str
    project_ids: list[str]
    expires_at: str
    url: str


class MeOut(BaseModel):
    authenticated: bool = False
    auth_enabled: bool = False
    user: UserOut | None = None
    csrf_token: str | None = None


class GitHubIn(BaseModel):
    """A repository connection as the console sends it.

    `token` and `secret` are optional *and* tri-state: omitted keeps what is
    stored, `""` clears it, a value replaces it. The API never returns either, so
    the console cannot round-trip them.
    """

    repo: str
    branch: str = "main"
    workflow: str = ""
    token: str | None = None
    secret: str | None = None
    dispatch: bool = True
