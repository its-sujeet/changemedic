"""Persistent model.

The *deployment ledger* is the spine of the whole system: every investigation
answers "what changed?" by diffing the current deployment against the last
deployment that was known to be healthy.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Project(Base):
    """One deployed service in one namespace: the unit everything else hangs off.

    A project owns its ledger, its policy document, its probe definition and
    (optionally) the kubeconfig of the cluster it lives in, so one ChangeMedic
    can hold more than one system without them sharing guardrails.
    """

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    environment: Mapped[str] = mapped_column(String(64), default="staging")
    service: Mapped[str] = mapped_column(String(128), index=True)
    namespace: Mapped[str] = mapped_column(String(128), index=True)
    # Path to a kubeconfig; empty means "in-cluster, else $KUBECONFIG".
    kubeconfig: Mapped[str] = mapped_column(String(1024), default="")
    # How to generate traffic against this service: method, path, headers, body,
    # what counts as a failed request, how many. Empty means no traffic
    # measurement — never the demo's POST /charge, which would report our own 404
    # as the service failing. Only the bootstrapped demo project seeds a probe.
    probe_json: Mapped[str] = mapped_column(Text, default="")
    # The regression suite stage 8 replays after a remediation: a JSON list of
    # HTTP checks (name, method, path, expect_status, body_contains). Empty means
    # "no regression claim", which the stage reports rather than hides.
    checks_json: Mapped[str] = mapped_column(Text, default="")
    # Rendered policy document for this project (YAML or JSON). Registration
    # always writes one (a scoped copy of the reference rules); empty only occurs
    # for rows written by hand, and then CM_POLICIES_PATH applies.
    policies_json: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Deployment(Base):
    __tablename__ = "deployments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    service: Mapped[str] = mapped_column(String(128), index=True)
    namespace: Mapped[str] = mapped_column(String(128), default="demo")
    environment: Mapped[str] = mapped_column(String(64), default="staging")

    helm_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chart_version: Mapped[str] = mapped_column(String(64), default="")
    image_repo: Mapped[str] = mapped_column(String(512), default="")
    image_tag: Mapped[str] = mapped_column(String(128), default="")
    image_digest: Mapped[str] = mapped_column(String(128), default="")
    values_hash: Mapped[str] = mapped_column(String(128), default="")
    # Rendered Helm values as JSON, captured at deploy time. This is what the
    # change set diffs, so "what changed" is evidence rather than inference.
    values_json: Mapped[str] = mapped_column(Text, default="{}")
    # `helm get manifest` at deploy time: the exact objects that ran. Stage 6
    # re-applies this, so a reproduction never depends on today's chart.
    manifest_yaml: Mapped[str] = mapped_column(Text, default="")
    commit_sha: Mapped[str] = mapped_column(String(64), default="")
    deployed_by: Mapped[str] = mapped_column(String(128), default="")

    # deployed -> healthy (survived) | failed (rollout never completed)
    status: Mapped[str] = mapped_column(String(32), default="deployed")
    is_last_good: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    deployed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    service: Mapped[str] = mapped_column(String(128), index=True)
    namespace: Mapped[str] = mapped_column(String(128), default="demo")
    severity: Mapped[str] = mapped_column(String(32), default="warning")

    # open | investigating | reproduced | awaiting_approval | verifying | resolved | failed
    status: Mapped[str] = mapped_column(String(32), default="open", index=True)
    title: Mapped[str] = mapped_column(String(512), default="")

    fault_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    trigger_source: Mapped[str] = mapped_column(String(32), default="manual")
    alert_name: Mapped[str] = mapped_column(String(128), default="")
    alert_fingerprint: Mapped[str] = mapped_column(String(64), default="", index=True)

    capsule_path: Mapped[str] = mapped_column(String(1024), default="")
    report_path: Mapped[str] = mapped_column(String(1024), default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    stages: Mapped[list[StageEvent]] = relationship(
        back_populates="incident", cascade="all, delete-orphan", order_by="StageEvent.stage"
    )


class StageEvent(Base):
    __tablename__ = "stage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    detail: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    incident: Mapped[Incident] = relationship(back_populates="stages")


class GitHubConnection(Base):
    """A repository whose pushes should reach one project.

    The token is write-only through the API: it is stored because dispatching a
    workflow needs it, and `has_token` is all the console ever sees back. A
    connection with no token still works — GitHub then calls the webhook and
    ChangeMedic records the commit, it just cannot start the deploy itself.
    """

    __tablename__ = "github_connections"

    project_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    repo: Mapped[str] = mapped_column(String(256), default="", index=True)
    branch: Mapped[str] = mapped_column(String(128), default="main")
    # Workflow file to dispatch on push (".github/workflows/deploy.yml"), or
    # empty for "record the commit, do not start anything".
    workflow: Mapped[str] = mapped_column(String(256), default="")
    token: Mapped[str] = mapped_column(Text, default="")
    # HMAC secret for X-Hub-Signature-256. Empty means CM_GITHUB_SECRET, and if
    # that is empty too the webhook is accepted unverified (documented).
    secret: Mapped[str] = mapped_column(Text, default="")
    dispatch: Mapped[bool] = mapped_column(Boolean, default=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


# --- access control -----------------------------------------------------------


class User(Base):
    """A person using the console: an admin over everything, or a client on their projects."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(256), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(16), default="client", index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProjectMember(Base):
    """Which projects a client user is allowed to see and manage."""

    __tablename__ = "project_members"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)


class LoginSession(Base):
    """A server-side session; only its hash is stored, plus the CSRF token."""

    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    csrf_token: Mapped[str] = mapped_column(String(64), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invite(Base):
    """An invite-only signup token, carrying the projects the new user gets."""

    __tablename__ = "invites"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(256), index=True)
    role: Mapped[str] = mapped_column(String(16), default="client")
    project_ids: Mapped[str] = mapped_column(Text, default="[]")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    """Who did what, for the actions a production review will ask about."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(256), default="")
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str] = mapped_column(String(256), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Commit(Base):
    """A push that touched a project's branch — the missing half of "what changed".

    The ledger says which *release* changed; this says which *commit* was pushed
    just before it, which is the question a developer actually asks first. It is
    evidence, not a deploy: nothing here marks a revision healthy.
    """

    __tablename__ = "commits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    repo: Mapped[str] = mapped_column(String(256), default="")
    sha: Mapped[str] = mapped_column(String(64), default="", index=True)
    ref: Mapped[str] = mapped_column(String(256), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[str] = mapped_column(String(200), default="")
    url: Mapped[str] = mapped_column(String(512), default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AiReview(Base):
    """A model's advisory reading of an incident's evidence.

    Immutable history: a new review for the same input is a new row, so the
    evaluation harness can compare models and prompts over time.
    """

    __tablename__ = "ai_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.id"), index=True
    )
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(128), default="")
    output_json: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkerLease(Base):
    """A short, renewable mutual-exclusion row shared by all API replicas."""

    __tablename__ = "worker_leases"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    holder: Mapped[str] = mapped_column(String(64), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AiPolicy(Base):
    """Per-project permissions for the AI agent.

    A project member owns these settings; the agent reads them on every run.
    """

    __tablename__ = "ai_policies"

    project_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("projects.id"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    autonomy: Mapped[str] = mapped_column(String(16), default="suggest")
    allowed_actions: Mapped[str] = mapped_column(Text, default='["review","patch"]')
    allowed_namespaces: Mapped[str] = mapped_column(Text, default="[]")
    max_risk: Mapped[str] = mapped_column(String(16), default="medium")
    updated_by: Mapped[str] = mapped_column(String(128), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AiAction(Base):
    """Every AI decision and what it was allowed to do, as an audit log."""

    __tablename__ = "ai_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.id"), index=True
    )
    project_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    action: Mapped[str] = mapped_column(String(32), default="review")
    decision: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(32), default="proposed")
    reason: Mapped[str] = mapped_column(Text, default="")
    input_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    model: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
