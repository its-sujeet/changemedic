"""Request/response contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# --- deployment webhook -------------------------------------------------------


class DeployEvent(BaseModel):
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
