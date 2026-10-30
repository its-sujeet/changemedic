"""The change set: what is different between the last good release and now.

This is the difference between "the pods are OOMKilled" (a symptom) and
"the memory limit dropped from 256Mi to 32Mi four minutes ago" (a cause).

Inputs are Helm-rendered values captured at deploy time, so the diff is over the
real configuration and not over a guess about it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# Values that always differ for reasons unrelated to an incident.
NOISE_KEYS = ("changemedic.io", "checksum/", "helm.sh/")

# Marker for "this key exists on one side of the diff only".
UNSET = "<unset>"

RESOURCE_KEYS = ("resources",)
PROBE_KEYS = ("probes", "readinessProbe", "livenessProbe", "startupProbe")
CONFIG_KEYS = ("env", "extraEnv", "config", "configmap", "envFrom")


@dataclass(frozen=True)
class Change:
    field: str
    from_value: Any
    to_value: Any

    def as_dict(self) -> dict[str, Any]:
        return {"field": self.field, "from": self.from_value, "to": self.to_value}


def flatten(values: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested mappings into dotted keys; lists stay atomic."""
    flat: dict[str, Any] = {}
    if isinstance(values, dict):
        for key, value in values.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if any(noise in path for noise in NOISE_KEYS):
                continue
            if isinstance(value, dict):
                flat.update(flatten(value, path))
            else:
                flat[path] = value
    else:
        flat[prefix] = values
    return flat


def _normalise(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return str(value)


def diff_values(
    old: dict[str, Any] | None, new: dict[str, Any] | None
) -> list[Change]:
    """Field-level differences between two rendered values documents."""
    old_flat = flatten(old or {})
    new_flat = flatten(new or {})
    changes: list[Change] = []

    for key in sorted(set(old_flat) | set(new_flat)):
        before = old_flat.get(key, UNSET)
        after = new_flat.get(key, UNSET)
        if _normalise(before) != _normalise(after):
            changes.append(Change(field=key, from_value=before, to_value=after))
    return changes


def _touches(changes: Iterable[Change], prefixes: tuple[str, ...]) -> bool:
    for change in changes:
        head = change.field.split(".")[0]
        if head in prefixes or change.field.startswith(prefixes):
            return True
    return False


def _minutes_between(before: datetime | None, after: datetime | None) -> float | None:
    if before is None or after is None:
        return None
    if before.tzinfo is None:
        before = before.replace(tzinfo=UTC)
    if after.tzinfo is None:
        after = after.replace(tzinfo=UTC)
    return round((after - before).total_seconds() / 60, 1)


def build_change_set(
    *,
    last_good: Any | None,
    current: Any | None,
    last_good_values: dict[str, Any] | None = None,
    current_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the capsule's ``change_set`` block.

    ``last_good`` and ``current`` are ledger rows (or anything with the same
    attributes). Values documents are passed separately so tests do not need a
    database.
    """
    if current is None:
        return {
            "image_changed": False,
            "config_changed": False,
            "resources_changed": False,
            "probe_changed": False,
            "changes": [],
            "edited": [],
            "added": [],
            "removed": [],
            "change_count": 0,
            "edited_count": 0,
            "resource_edits": [],
            "reason": "no deployment recorded for this service",
        }

    if last_good is None:
        return {
            "image_changed": False,
            "config_changed": False,
            "resources_changed": False,
            "probe_changed": False,
            "changes": [],
            "edited": [],
            "added": [],
            "removed": [],
            "change_count": 0,
            "edited_count": 0,
            "resource_edits": [],
            "current_revision": getattr(current, "helm_revision", None),
            "reason": "no last-good deployment to compare against",
        }

    changes = diff_values(last_good_values, current_values)
    # A key that exists on one side only is usually a chart default being filled
    # in, not an operator edit. Keep it, but do not let it inflate the change
    # count or the hypothesis wording.
    edited = [c for c in changes if c.from_value != UNSET and c.to_value != UNSET]
    added = [c for c in changes if c.from_value == UNSET]
    removed = [c for c in changes if c.to_value == UNSET]

    image_changed = getattr(last_good, "image_digest", "") != getattr(current, "image_digest", "") or (
        getattr(last_good, "image_tag", "") != getattr(current, "image_tag", "")
    )
    if not image_changed:
        image_changed = any(c.field.startswith("image") for c in changes)

    return {
        "image_changed": image_changed,
        "config_changed": _touches(changes, CONFIG_KEYS),
        "resources_changed": _touches(changes, RESOURCE_KEYS),
        "probe_changed": _touches(changes, PROBE_KEYS),
        "changes": [c.as_dict() for c in changes],
        "edited": [c.as_dict() for c in edited],
        "added": [c.as_dict() for c in added],
        "removed": [c.as_dict() for c in removed],
        "change_count": len(changes),
        "edited_count": len(edited),
        # The edits that a human would call "the change", e.g.
        # resources.limits.memory 256Mi -> 32Mi.
        "resource_edits": [c.as_dict() for c in edited if c.field.split(".")[0] in RESOURCE_KEYS],
        "delta_minutes": _minutes_between(
            getattr(last_good, "deployed_at", None), getattr(current, "deployed_at", None)
        ),
        "last_good_revision": getattr(last_good, "helm_revision", None),
        "current_revision": getattr(current, "helm_revision", None),
        "commit": getattr(current, "commit_sha", ""),
    }
