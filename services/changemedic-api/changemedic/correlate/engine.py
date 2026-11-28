"""Rule-based correlation: evidence -> ranked hypotheses.

Deliberately heuristic, not "AI". Each rule fires on observable evidence and
every hypothesis carries the capsule paths that produced it, so a reviewer can
check the reasoning. Rules are ordered by specificity; confidence encodes how
much of the evidence agrees.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

IMAGE_PULL_REASONS = ("ImagePullBackOff", "ErrImagePull", "InvalidImageName")
CRASH_REASONS = ("CrashLoopBackOff", "Error")


@dataclass(frozen=True)
class Hypothesis:
    fault_class: str
    confidence: float
    statement: str
    evidence: tuple[str, ...]


def _contains(values: Iterable[str] | None, *needles: str) -> bool:
    haystack = " ".join(values or []).lower()
    return any(n.lower() in haystack for n in needles)


def _describe_edits(edits: list[dict[str, Any]], noun: str, limit: int = 2) -> str:
    """Render change-set edits as ``memory 256Mi -> 32Mi``."""
    parts = []
    for edit in edits[:limit]:
        field = str(edit.get("field", "")).split(".", 1)[-1]
        parts.append(f"{field} {edit.get('from')} -> {edit.get('to')}")
    text = f"{len(edits)} {noun}" + ("s" if len(edits) != 1 else "") + ": " + "; ".join(parts)
    if len(edits) > limit:
        text += f" (+{len(edits) - limit} more)"
    return text


def _event_refs(events: list[dict[str, Any]], *reasons: str) -> list[str]:
    refs: list[str] = []
    for event in events:
        if event.get("reason") in reasons or (
            event.get("warning") and any(r.lower() in str(event.get("reason", "")).lower() for r in reasons)
        ):
            ref = f"events.json#{event.get('reason')}:{event.get('object', '')}"
            if ref not in refs:
                refs.append(ref)
    return refs[:3]


def correlate(
    summary: dict[str, Any],
    deployment: list[dict[str, Any]] | dict[str, Any] | None,
    events: list[dict[str, Any]] | None,
    change_set: dict[str, Any] | None = None,
    metrics: dict[str, Any] | None = None,
    logs: dict[str, Any] | None = None,
) -> list[Hypothesis]:
    """Score every fault class that the evidence supports, best first."""
    summary = summary or {}
    events = events or []
    change_set = change_set or {}
    metrics = metrics or {}

    waiting = summary.get("waiting_reasons") or []
    terminated = summary.get("terminated_reasons") or []
    ready = int(summary.get("pods_ready") or 0)
    total = int(summary.get("pods_total") or 0)
    restarts = int(summary.get("restarts_total") or 0)
    error_rate = float(metrics.get("error_rate") or 0.0)
    logs = logs or {}
    new_signature = bool(logs.get("new_error_signature"))

    deps = deployment if isinstance(deployment, list) else [deployment] if deployment else []
    stalled = any(d.get("progressing") == "ProgressDeadlineExceeded" for d in deps)
    ready_replicas = max((int(d.get("ready") or 0) for d in deps), default=ready)

    found: list[Hypothesis] = []

    # A new log signature after a deployment is worth investigating even when
    # pod state is green: the pods are Running and Ready, but the workload is
    # emitting exceptions. Evidence points at the capsule's log reading.
    if new_signature and change_set.get("change_count", 0) > 0:
        found.append(
            Hypothesis(
                "code_regression",
                0.62,
                "A new error signature appeared in the logs after "
                + _describe_edits(change_set.get("changes") or [], "edit"),
                ("logs/signatures.json", "changeset.json"),
            )
        )

    if _contains(waiting, *IMAGE_PULL_REASONS):
        found.append(
            Hypothesis(
                "image_pull",
                0.92,
                f"Pods cannot start: {', '.join(waiting)}; the image reference is unusable",
                ("summary.json#waiting_reasons",)
                + tuple(_event_refs(events, "Failed", "ErrImagePull", "FailedToRetrieveImagePullSecret")),
            )
        )

    if "OOMKilled" in terminated:
        confidence = 0.86 + (0.05 if change_set.get("resources_changed") else 0.0)
        statement = "Container killed for exceeding its memory limit"
        edits = change_set.get("resource_edits") or []
        # For an OOM kill the memory limit is the salient edit; CPU/request
        # changes in the same release are true but not the cause.
        memory_edits = [e for e in edits if "memory" in str(e.get("field", ""))]
        if memory_edits:
            edits = memory_edits
        if edits:
            statement += " after " + _describe_edits(edits, "resource edit")
        found.append(
            Hypothesis(
                "oom_killed",
                round(min(confidence, 0.95), 2),
                statement,
                ("summary.json#terminated_reasons", "summary.json#restarts_total", "changeset.json#resource_edits")
                + tuple(_event_refs(events, "OOMKilling", "BackOff")),
            )
        )

    if _contains(waiting, *CRASH_REASONS) and "OOMKilled" not in terminated:
        found.append(
            Hypothesis(
                "crash_loop",
                0.74,
                f"Container exited and restarted {restarts} time(s) without an OOM kill",
                ("summary.json#waiting_reasons", "summary.json#restarts_total")
                + tuple(_event_refs(events, "BackOff", "Failed")),
            )
        )

    if (
        total
        and ready < total
        and not _contains(waiting, *IMAGE_PULL_REASONS, *CRASH_REASONS)
        and (stalled or ready_replicas == 0)
    ):
        found.append(
            Hypothesis(
                "readiness_failure",
                0.71,
                "Pods run but never become Ready; the Service has no usable endpoints",
                ("summary.json#pods_ready", "deployment.json#progressing")
                + tuple(_event_refs(events, "Unhealthy", "FailedMount")),
            )
        )

    # `total` guards the case where the collector saw no pods at all: with no
    # pods there is no traffic measurement, and 0/0 would read as "all Ready".
    if error_rate >= 0.2 and total and ready >= total and not waiting:
        confidence = 0.78 if change_set.get("image_changed") else 0.64
        found.append(
            Hypothesis(
                "code_regression",
                confidence,
                f"Pods are Ready but {error_rate:.0%} of replayed requests fail; "
                "the cluster looks healthy",
                (
                    "metrics/error_rate.json",
                    "summary.json#pods_ready",
                )
                + (("changeset.json#image_changed",) if change_set.get("image_changed") else ()),
            )
        )

    order = {
        "image_pull": 0,
        "oom_killed": 1,
        "crash_loop": 2,
        "readiness_failure": 3,
        "code_regression": 4,
    }
    return sorted(found, key=lambda h: (-h.confidence, order.get(h.fault_class, 9)))


def correlate_capsule(root: Path | str, metrics: dict[str, Any] | None = None) -> list[Hypothesis]:
    """Correlate a capsule directory produced by the collectors."""
    root = Path(root)

    def read(name: str, default: Any) -> Any:
        path = root / name
        return json.loads(path.read_text()) if path.exists() else default

    capsule = read("capsule.json", {})
    return correlate(
        summary=read("summary.json", {}),
        deployment=read("deployment.json", []),
        events=read("events.json", []),
        change_set=capsule.get("change_set") or {},
        # A capsule carries its own measurement, so re-deriving the hypotheses
        # offline (a reviewer, the CI gate) sees exactly what the pipeline saw.
        metrics=metrics if metrics is not None else read("metrics/reading.json", {}),
    )
