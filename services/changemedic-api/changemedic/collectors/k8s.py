"""Kubernetes evidence extraction.

The pure functions in this module take API objects (or anything with the same
attributes) and return plain dicts. That keeps them unit-testable without a
cluster — which matters, because these are the functions that decide whether an
incident is explainable.

The thin ``collect()`` wrapper at the bottom is the only part that talks to the
API server.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .capsule import redact_env

WARNING_REASONS = {
    "FailedScheduling",
    "FailedMount",
    "FailedAttachVolume",
    "Failed",
    "BackOff",
    "Unhealthy",
    "OOMKilling",
    "Evicted",
    "FailedCreate",
    "FailedKillPod",
}


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="seconds")
    return str(value) if value else ""


def pod_inventory(pods: list[Any]) -> list[dict[str, Any]]:
    """One row per pod with the fields that explain a failure mode."""
    rows: list[dict[str, Any]] = []
    for pod in pods:
        status = _get(pod, "status")
        spec = _get(pod, "spec")
        metadata = _get(pod, "metadata")
        containers = _get(status, "container_statuses", None) or []
        container = containers[0] if containers else None

        last_state = _get(container, "last_state") if container else None
        terminated = _get(last_state, "terminated") if last_state else None
        waiting = _get(_get(container, "state") if container else None, "waiting")

        conditions = {
            _get(c, "type"): _get(c, "status") for c in (_get(status, "conditions") or [])
        }

        rows.append(
            {
                "name": _get(metadata, "name", ""),
                "phase": _get(status, "phase", ""),
                "ready": conditions.get("Ready") == "True",
                "restarts": int(_get(container, "restart_count", 0) or 0),
                "image": _get(container, "image", ""),
                "image_id": _get(container, "image_id", ""),
                "node": _get(spec, "node_name", ""),
                "waiting_reason": _get(waiting, "reason", ""),
                "last_terminated_reason": _get(terminated, "reason", ""),
                "last_exit_code": _get(terminated, "exit_code"),
                "last_started_at": _iso(_get(terminated, "finished_at")),
                "created_at": _iso(_get(metadata, "creation_timestamp")),
            }
        )
    return sorted(rows, key=lambda r: r["created_at"])


def pod_env(pods: list[Any]) -> dict[str, Any]:
    """Redacted environment of the first container, for the change set."""
    for pod in pods:
        spec = _get(pod, "spec")
        containers = _get(spec, "containers") or []
        if not containers:
            continue
        env = {
            _get(item, "name", ""): _get(item, "value") or ""
            for item in (_get(containers[0], "env") or [])
        }
        return redact_env({k: v for k, v in env.items() if k})
    return {}


def relevant_events(events: list[Any], pods: list[Any], service: str) -> list[Any]:
    """Events about objects this investigation can actually see.

    A namespace keeps events for an hour, so the fifth incident in a day
    inherits the first four: `Unhealthy: Pod/payments-api-f57ffdb55-h848x` is a
    true event about a ReplicaSet that no longer exists. Left in, the evidence
    list reads as though unrelated pods were failing *now*. Keeping the events
    whose object is one of the current pods (or the workload itself) makes each
    evidence reference mean "this incident".
    """
    names = {_get(_get(pod, "metadata"), "name", "") for pod in pods} | {service}
    return [
        event for event in events if _get(_get(event, "involved_object"), "name", "") in names
    ]


def event_digest(events: list[Any], limit: int = 200) -> list[dict[str, Any]]:
    """Normalise events into a stable, sortable list.

    Identical events are collapsed: the kubelet repeats BackOff every few
    seconds, and citing the same line three times makes a hypothesis look like
    it has more support than it does.
    """
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for event in events:
        reason = _get(event, "reason", "") or ""
        row = {
            "reason": reason,
            "type": _get(event, "type", ""),
            "count": int(_get(event, "count", 1) or 1),
            "object": f"{_get(_get(event, 'involved_object'), 'kind', '')}/"
            f"{_get(_get(event, 'involved_object'), 'name', '')}",
            "message": (_get(event, "message", "") or "")[:500],
            "last_seen": _iso(_get(event, "last_timestamp") or _get(event, "event_time")),
            "warning": reason in WARNING_REASONS or _get(event, "type") == "Warning",
        }
        key = (row["reason"], row["object"], row["message"])
        previous = rows.get(key)
        if previous is None:
            rows[key] = row
        elif row["last_seen"] >= previous["last_seen"]:
            row["count"] = max(row["count"], previous["count"])
            rows[key] = row
        else:
            previous["count"] = max(previous["count"], row["count"])

    ordered = sorted(rows.values(), key=lambda r: (r["last_seen"], r["object"]))
    return ordered[-limit:]


def deployment_state(deployments: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for dep in deployments:
        status = _get(dep, "status")
        spec = _get(dep, "spec")
        metadata = _get(dep, "metadata")
        conditions = [
            {
                "type": _get(c, "type", ""),
                "status": _get(c, "status", ""),
                "reason": _get(c, "reason", ""),
                "message": (_get(c, "message", "") or "")[:300],
            }
            for c in (_get(status, "conditions") or [])
        ]
        rows.append(
            {
                "name": _get(metadata, "name", ""),
                "generation": _get(metadata, "generation"),
                "observed_generation": _get(status, "observed_generation"),
                "replicas": _get(spec, "replicas"),
                "updated": _get(status, "updated_replicas"),
                "ready": _get(status, "ready_replicas"),
                "available": _get(status, "available_replicas"),
                "conditions": conditions,
                "progressing": next(
                    (c["reason"] for c in conditions if c["type"] == "Progressing"), ""
                ),
            }
        )
    return rows


def summarise(pods: list[dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    """Cheap one-glance signal used by the correlator and the report header."""
    return {
        "pods_total": len(pods),
        "pods_ready": sum(1 for p in pods if p["ready"]),
        "restarts_total": sum(p["restarts"] for p in pods),
        "waiting_reasons": sorted({p["waiting_reason"] for p in pods if p["waiting_reason"]}),
        "terminated_reasons": sorted(
            {p["last_terminated_reason"] for p in pods if p["last_terminated_reason"]}
        ),
        "warning_events": sum(1 for e in events if e["warning"]),
    }
