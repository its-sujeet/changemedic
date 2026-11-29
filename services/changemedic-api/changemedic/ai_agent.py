"""Per-project AI agent with developer-owned permissions.

The agent reads the same evidence as the advisory reviewer, but its decisions
are constrained by an ``AiPolicy`` owned by a project member. Every decision is
written to ``ai_actions`` so the developer can see exactly what it saw, what it
was allowed to do, and what it did. It can auto-execute only the existing,
tested remediation path — never arbitrary code.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from . import ai
from .config import Settings, get_settings
from .models import AiAction, AiPolicy, Incident

ACTIONS = ("review", "patch", "remediate", "none")
RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
AUTONOMY = ("off", "suggest", "approve", "auto")
DEFAULT_ALLOWED = ["review", "patch"]


def policy_dict(row: AiPolicy | None, project_id: str = "") -> dict[str, Any]:
    if row is None:
        return {
            "project_id": project_id,
            "enabled": False,
            "autonomy": "suggest",
            "allowed_actions": list(DEFAULT_ALLOWED),
            "allowed_namespaces": [],
            "max_risk": "medium",
            "updated_by": "",
            "updated_at": "",
        }
    return {
        "project_id": row.project_id,
        "enabled": bool(row.enabled),
        "autonomy": row.autonomy,
        "allowed_actions": json.loads(row.allowed_actions or "[]"),
        "allowed_namespaces": json.loads(row.allowed_namespaces or "[]"),
        "max_risk": row.max_risk,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
    }


def get_policy(db: Any, project_id: str) -> dict[str, Any]:
    row = db.scalar(select(AiPolicy).where(AiPolicy.project_id == project_id))
    return policy_dict(row, project_id)


def set_policy(
    db: Any,
    project_id: str,
    actor_email: str,
    *,
    enabled: bool | None = None,
    autonomy: str | None = None,
    allowed_actions: list[str] | None = None,
    allowed_namespaces: list[str] | None = None,
    max_risk: str | None = None,
) -> dict[str, Any]:
    if autonomy is not None and autonomy not in AUTONOMY:
        raise ValueError(f"autonomy must be one of {', '.join(AUTONOMY)}")
    if max_risk is not None and max_risk not in RISK_ORDER:
        raise ValueError("max_risk must be low, medium or high")
    if allowed_actions is not None:
        bad = [a for a in allowed_actions if a not in ACTIONS]
        if bad:
            raise ValueError(f"unknown allowed action(s): {', '.join(bad)}")
    row = db.scalar(select(AiPolicy).where(AiPolicy.project_id == project_id))
    if row is None:
        row = AiPolicy(project_id=project_id)
        db.add(row)
    if enabled is not None:
        row.enabled = bool(enabled)
    if autonomy is not None:
        row.autonomy = autonomy
    if allowed_actions is not None:
        row.allowed_actions = json.dumps(allowed_actions)
    if allowed_namespaces is not None:
        row.allowed_namespaces = json.dumps(allowed_namespaces)
    if max_risk is not None:
        row.max_risk = max_risk
    row.updated_by = actor_email
    row.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(row)
    return policy_dict(row, project_id)


AGENT_INSTRUCTION = """You are a ChangeMedic incident agent. Return ONLY JSON with
keys action, reason, risk, confidence, patch. action is one of review, patch,
remediate, none. Use remediate only when a deployment change clearly caused a
fault and the proven action is a rollback. Use patch only for a small code diff.
Never invent evidence."""


def _decision_prompt(context_text: str, policy: dict[str, Any]) -> str:
    return (
        context_text
        + "\n\nPERMISSIONS granted by the project developer:\n"
        + json.dumps(
            {
                "autonomy": policy["autonomy"],
                "allowed_actions": policy["allowed_actions"],
                "max_risk": policy["max_risk"],
            },
            sort_keys=True,
        )
        + "\nYou may only choose an action listed there."
    )


def parse_decision(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("model did not return a JSON object")
    action = str(raw.get("action") or "none")
    if action not in ACTIONS:
        action = "none"
    risk = str(raw.get("risk") or "medium")
    if risk not in RISK_ORDER:
        risk = "medium"
    try:
        confidence = float(raw.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "action": action,
        "reason": str(raw.get("reason") or "")[:1000],
        "risk": risk,
        "confidence": round(max(0.0, min(1.0, confidence)), 3),
        "patch": str(raw.get("patch") or "")[:20000],
    }


def decide(
    incident_id: str,
    *,
    settings: Settings | None = None,
    provider: Any | None = None,
    db: Any,
) -> dict[str, Any]:
    """Ask the model, apply the project's permissions, and log everything."""
    settings = settings or get_settings()
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise LookupError(incident_id)
    policy = get_policy(db, incident.project_id)
    context_text = json.dumps(ai.context(db, incident), sort_keys=True, default=str)
    context_text = context_text[: settings.ai_max_input_chars]
    digest = hashlib.sha256((context_text + json.dumps(policy, sort_keys=True)).encode()).hexdigest()
    model = "fixed"

    if not policy["enabled"] or policy["autonomy"] == "off":
        decision = {
            "action": "none", "reason": "AI agent disabled by project policy",
            "risk": "low", "confidence": 0.0, "patch": "",
        }
        status = "blocked"
    else:
        active = provider or ai.HTTPProvider(settings)
        model = getattr(active, "model", "fixed")
        try:
            decision = parse_decision(active.complete(AGENT_INSTRUCTION, _decision_prompt(context_text, policy)))
        except Exception as exc:  # noqa: BLE001 - a model outage is a logged event
            # The agent still has deterministic evidence from the capsule: if a
            # fault class was proven, propose the policy-approved remediation;
            # otherwise just review. Never silently do nothing on an outage.
            action = "remediate" if incident.fault_class and not incident.verified else "review"
            decision = {
                "action": action,
                "reason": (
                    f"model unavailable ({type(exc).__name__}); deterministic fallback on "
                    f"fault_class={incident.fault_class or 'unknown'}"
                ),
                "risk": "low" if incident.fault_class else "medium",
                "confidence": float(incident.confidence or 0.5),
                "patch": "",
            }
            model = "fallback-rules"
        status = "proposed"
        if decision["action"] == "none":
            status = "recorded"
        elif decision["action"] not in policy["allowed_actions"]:
            decision["reason"] += "; action not permitted by project policy"
            status = "blocked"
        elif RISK_ORDER[decision["risk"]] > RISK_ORDER[policy["max_risk"]]:
            decision["reason"] += "; risk exceeds the project limit"
            status = "blocked"
        elif policy["allowed_namespaces"] and incident.namespace not in policy["allowed_namespaces"]:
            decision["reason"] += "; namespace not permitted by project policy"
            status = "blocked"
        elif decision["action"] == "remediate" and not incident.fault_class:
            decision["reason"] += "; no proven fault class to remediate"
            status = "blocked"
        elif policy["autonomy"] == "auto" and decision["action"] == "remediate":
            status = "queued"

    row = AiAction(
        incident_id=incident_id,
        project_id=incident.project_id,
        action=decision["action"],
        decision=json.dumps(decision),
        status=status,
        reason=decision["reason"],
        input_hash=digest,
        model=model,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "status": status,
        "model": model,
        "policy": policy,
        **decision,
        "created_at": row.created_at.isoformat() if row.created_at else "",
    }


def execute(log_id: int) -> dict[str, Any]:
    """Run the one action the policy allowed: a tested, approved remediation."""
    from .db import SessionLocal
    from .pipeline import remediate_incident

    db = SessionLocal()
    try:
        row = db.scalar(select(AiAction).where(AiAction.id == log_id))
        if row is None:
            raise LookupError(log_id)
        if row.status != "queued":
            return {"status": row.status, "detail": "not queued for execution"}
        remediate_incident(row.incident_id, approved=True)
        row.status = "applied"
        row.reason = (row.reason + "; approved remediation executed by AI policy").strip("; ")
        db.commit()
        return {"status": row.status, "detail": row.reason}
    finally:
        db.close()
