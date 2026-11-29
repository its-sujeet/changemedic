"""Runtime configuration. Everything is environment-driven so the same image
runs on Minikube, EKS, or any kubeconfig cluster."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CM_", env_file=".env", extra="ignore")

    app_name: str = "changemedic"
    version: str = "0.1.0"

    # observe: evidence only | assist: reproduce + propose, human approves | auto: policy decides
    mode: Literal["observe", "assist", "auto"] = "assist"

    watched_service: str = "payments-api"
    watched_namespace: str = "demo"

    # Namespaces ChangeMedic is allowed to remediate (comma separated).
    guard_allowed_namespaces: str = "demo"
    repro_namespace_prefix: str = "cm-repro-"
    repro_ttl_minutes: int = 30
    # Must exceed the probes' initial delay + period x failureThreshold, or a
    # reproduction reports the rollout instead of the revision.
    repro_settle_seconds: int = 15
    # A rate over a long window still contains the pre-fix minutes immediately
    # after a remediation, so stage 8 would call every correct rollback a
    # failure. Wait this long (traffic only), then read a window no longer than
    # it, so the reading covers post-fix requests only.
    verify_settle_seconds: int = 75
    verify_window: str = "1m"
    max_concurrent_remediations: int = 1

    data_dir: Path = Path("data")
    database_url: str = ""
    storage_backend: Literal["fs", "s3"] = "fs"
    storage_bucket: str = ""
    storage_class: str = ""

    # Metrics: auto = Prometheus, then a bounded replay; none = record the hole.
    metrics_source: Literal["auto", "prometheus", "probe", "none"] = "auto"
    prometheus_url: str = "http://prometheus-operated.monitoring.svc:9090"
    external_url: str = "http://localhost:8080"

    # Built-in active monitoring: probe every enabled project on a timer and
    # open an incident automatically when the failure rate stays high. The
    # developer does not need to install Prometheus or configure an alert rule.
    monitor_enabled: bool = True
    monitor_interval_seconds: int = 15
    monitor_error_rate: float = 0.2
    monitor_min_requests: int = 10
    monitor_dedupe_minutes: int = 15

    # Optional log watcher: query Loki for panic/traceback/500 bursts and open
    # the same kind of incident as the probe watcher. Off unless a log stack
    # exists (the chart enables it when Loki is installed).
    logwatch_enabled: bool = False
    loki_url: str = "http://loki.observability.svc:3100"
    logwatch_interval_seconds: int = 30
    logwatch_min_events: int = 5
    logwatch_window: str = "2m"
    logwatch_dedupe_minutes: int = 15

    # Optional AI reviewer: an OpenAI-compatible chat endpoint. Advisory only —
    # its output is stored next to a hash of the exact input and never changes a
    # fault class or triggers a remediation.
    ai_enabled: bool = False
    ai_url: str = ""
    ai_model: str = "gpt-4o-mini"
    ai_key: str = ""
    # Free-tier bridges rate-limit hard; try these models in order on 429.
    ai_fallback_models: str = ""
    ai_max_input_chars: int = 12000

    # Optional Shirudo attestation file, written by an operator on the node.
    # Read-only: ChangeMedic never loads or signs a upatch itself.
    shirudo_state_path: str = ""

    # Admin-only demo control surface (break/heal/trigger events). Off unless a
    # demo install explicitly turns it on.
    demo_controls_enabled: bool = False

    # GitHub: the API base is overridable so tests (and GitHub Enterprise) never
    # reach the public service. `github_secret` is the default HMAC secret for a
    # repo connection that does not carry its own.
    github_api_url: str = "https://api.github.com"
    github_secret: str = ""
    github_timeout: float = 10.0

    # Access control. Off by default for a trusted single-user install; the
    # Helm chart turns it on. Production deployments must also set a bootstrap
    # admin password and a token encryption key.
    auth_enabled: bool = False
    admin_email: str = "admin@changemedic.local"
    admin_password: str = "cm-admin-2026"
    session_ttl_hours: int = 12
    # Demo-only: prefill the login forms and keep the seeded admin password in
    # sync with the value above. Off by default for real installs.
    demo_login_enabled: bool = False
    demo_client_email: str = "showcase-checkout@example.com"
    demo_client_password: str = "showcase-checkout-123"
    token_encryption_key: str = ""

    # Optional Grafana base URL for the per-project dashboard link in the console.
    grafana_url: str = ""

    policies_path: Path = Path("/etc/changemedic/policies.yaml")
    repro_image: str = "ghcr.io/its-sujeet/changemedic-payments-api:1.0.0"
    chart_ref: str = "deploy/charts/payments-api"

    @property
    def allowed_namespaces(self) -> list[str]:
        return [n.strip() for n in self.guard_allowed_namespaces.split(",") if n.strip()]

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'changemedic.db').as_posix()}"

    @property
    def capsule_dir(self) -> Path:
        return self.data_dir / "capsules"


@lru_cache
def get_settings() -> Settings:
    return Settings()
