"""AI review of an incident — advisory, read-only, reproducible.

The deterministic rule engine stays the authority on `fault_class`. This module
asks a model to explain the same evidence and to suggest next checks; its output
is stored next to a hash of the exact input and shown as *AI review (advisory)*.
It never writes to a cluster, never changes an incident's fault class, and never
calls a remediation endpoint.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from sqlalchemy import select

from .changeset import build_change_set
from .config import Settings, get_settings
from .db import SessionLocal
from .models import AiReview, Deployment, Incident, StageEvent

log = logging.getLogger("changemedic.ai")

FIELDS = ("summary", "fault_class", "confidence", "next_checks", "risk")
CLASSES = {
    "image_pull",
    "crash_loop",
    "oom_killed",
    "readiness_failure",
    "code_regression",
    "unknown",
}


class Provider(Protocol):
    def complete(self, instruction: str, payload: str) -> dict[str, Any]: ...


@dataclass
class FixedProvider:
    """Deterministic provider for tests and for the offline evaluation harness."""

    answer: dict[str, Any]

    def complete(self, instruction: str, payload: str) -> dict[str, Any]:
        return dict(self.answer)


class HTTPProvider:
    """Any OpenAI-compatible chat-completions endpoint (including a local Ollama)."""

    def __init__(self, settings: Settings):
        self.url = settings.ai_url.rstrip("/") + "/chat/completions"
        self.model = settings.ai_model
        self.models = [self.model] + [
            part.strip()
            for part in settings.ai_fallback_models.split(",")
            if part.strip()
        ]
        self.key = settings.ai_key
        self.timeout = 20.0

    def complete(self, instruction: str, payload: str) -> dict[str, Any]:
        headers = {"content-type": "application/json"}
        if self.key:
            headers["authorization"] = f"Bearer {self.key}"
        reminder = ""
        # Free-tier models occasionally answer with a partial object (or prose)
        # and rate-limit hard. A partial answer gets an explicit reminder; a 429
        # gets a short pause and the next model in the fallback list. The final
        # object still goes through validate().
        model_index = 0
        for _attempt in range(6):
            user = payload if not reminder else payload + "\n\n" + reminder
            response = httpx.post(
                self.url,
                headers=headers,
                json={
                    "model": self.models[model_index % len(self.models)],
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": instruction},
                        {"role": "user", "content": user},
                    ],
                    "response_format": {"type": "json_object"},
                },
                timeout=self.timeout,
            )
            if response.status_code == 429:
                # Do not hammer a free lane that just told us to slow down.
                import time

                time.sleep(min(3 * (model_index + 1), 12))
                model_index += 1
                continue
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            try:
                parsed = json.loads(content)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                expected = {"summary", "fault_class", "confidence", "next_checks", "risk"}
                plausible = (
                    expected.issubset(parsed)
                    and isinstance(parsed.get("next_checks"), list)
                    and bool([c for c in parsed["next_checks"] if isinstance(c, str) and c.strip()])
                    and len(str(parsed.get("summary") or "").strip()) >= 20
                )
                if plausible:
                    return parsed
            reminder = (
                "Your previous reply was not a JSON object with exactly the keys "
                "summary, fault_class, confidence, next_checks and risk. Return only "
                "that JSON object now, with no markdown or explanation."
            )
        raise ValueError("model did not return a valid review object after 6 attempts")


def _bounded(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"… ({len(text)} chars total)"


def context(db: Any, incident: Incident) -> dict[str, Any]:
    """The evidence the model is allowed to see. No secrets, no raw manifests."""
    stages = [
        {"name": s.name, "status": s.status, "detail": _bounded(s.detail or "", 400)}
        for s in db.scalars(
            select(StageEvent).where(StageEvent.incident_id == incident.id).order_by(StageEvent.stage)
        )
    ]
    rows = list(
        db.scalars(
            select(Deployment)
            .where(Deployment.project_id == incident.project_id)
            .order_by(Deployment.id.desc())
            .limit(2)
        )
    )
    rows.reverse()  # oldest first, so build_change_set's "before/after" is right
    changes: list[dict[str, Any]] = []
    if len(rows) == 2:
        try:
            cs = build_change_set(rows[0], rows[1])
            changes = [
                {"field": c.field, "before": _bounded(str(c.before), 120), "after": _bounded(str(c.after), 120)}
                for c in cs.changes[:20]
            ]
        except Exception:  # noqa: BLE001 - a malformed row must not break review
            changes = []
    files: list[str] = []
    if incident.capsule_path:
        from pathlib import Path

        manifest = Path(incident.capsule_path) / "manifest.sha256"
        if manifest.exists():
            files = [line.split(None, 1)[-1] for line in manifest.read_text().splitlines() if line][:40]

    return {
        "incident": {
            "id": incident.id,
            "title": incident.title,
            "service": incident.service,
            "namespace": incident.namespace,
            "trigger_source": incident.trigger_source,
            "severity": incident.severity,
            "rule_fault_class": incident.fault_class,
            "rule_confidence": incident.confidence,
        },
        "stages": stages,
        "deployment_changes": changes,
        "capsule_files": files,
    }


INSTRUCTION = """You are an incident analyst. You receive structured evidence from
ChangeMedic, never raw logs with credentials. Return ONLY a JSON object with:
summary (string), fault_class (one of image_pull, crash_loop, oom_killed,
readiness_failure, code_regression, unknown), confidence (0..1), next_checks
(array of strings), risk (one of low, medium, high). Be conservative: if the
evidence does not support a class, use unknown. Do not propose commands."""


def validate(raw: dict[str, Any]) -> dict[str, Any]:
    missing = [f for f in FIELDS if f not in raw]
    if missing:
        raise ValueError(f"model output is missing fields: {', '.join(missing)}")
    fault = str(raw["fault_class"])
    # Advisory output: an unfamiliar label is recorded as `unknown` rather than
    # throwing away an otherwise useful explanation. The rule engine remains the
    # authority on the incident's real fault_class.
    if fault not in CLASSES:
        fault = "unknown"
    confidence = float(raw["confidence"])
    if not 0 <= confidence <= 1:
        raise ValueError("confidence must be between 0 and 1")
    checks = raw["next_checks"]
    if not isinstance(checks, list) or not all(isinstance(c, str) for c in checks):
        raise ValueError("next_checks must be a list of strings")
    if not [c for c in checks if c.strip()]:
        raise ValueError("next_checks must contain at least one check")
    if len(str(raw["summary"]).strip()) < 20:
        raise ValueError("summary is too short to be useful")
    if str(raw["risk"]) not in {"low", "medium", "high"}:
        raise ValueError("risk must be low, medium or high")
    return {
        "summary": str(raw["summary"]),
        "fault_class": fault,
        "confidence": round(confidence, 3),
        "next_checks": [_bounded(c, 300) for c in checks[:8]],
        "risk": str(raw["risk"]),
    }


def review(
    incident_id: str,
    *,
    settings: Settings | None = None,
    provider: Provider | None = None,
    db: Any = None,
) -> dict[str, Any]:
    """Run a review and persist it. Raises on provider failure; writes nothing else."""
    settings = settings or get_settings()
    own_db = db is None
    db = db or SessionLocal()
    try:
        incident = db.get(Incident, incident_id)
        if incident is None:
            raise LookupError(incident_id)
        payload = context(db, incident)
        text = json.dumps(payload, sort_keys=True, default=str)
        if len(text) > settings.ai_max_input_chars:
            text = text[: settings.ai_max_input_chars]
        digest = hashlib.sha256(text.encode()).hexdigest()

        cached = db.scalar(
            select(AiReview)
            .where(AiReview.incident_id == incident_id, AiReview.input_hash == digest)
            .order_by(AiReview.id.desc())
        )
        if cached is not None:
            return json.loads(cached.output_json) | {"input_hash": digest, "cached": True}

        active = provider or HTTPProvider(settings)
        result = validate(active.complete(INSTRUCTION, text))
        stored = {
            **result,
            "model": getattr(active, "model", "fixed"),
            "input_hash": digest,
            "cached": False,
            "reviewed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        db.add(
            AiReview(
                incident_id=incident_id,
                input_hash=digest,
                model=str(stored["model"]),
                output_json=json.dumps(stored),
            )
        )
        db.commit()
        return stored
    finally:
        if own_db:
            db.close()
