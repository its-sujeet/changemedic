"""Recover the evidence a thin webhook did not send.

A CI job that reports a deploy with only `image` and `helm_revision` gives the
ledger enough to attribute a change but not enough to *reproduce* it: stage 6
re-applies the manifest that was running, and stage 7 needs to know which
revision was healthy. Sending `helm get manifest` from every pipeline is the
right fix, and the demo workflow now does it — but an install that already has
thin rows should not be permanently unable to reproduce.

So at investigation time, when the ledger row for the running revision has no
manifest, the manifest is taken from the object the collector actually read.
That is still evidence, and the capsule records that it was captured at
investigation time rather than at deploy time, so nobody mistakes the two.
"""

from __future__ import annotations

from typing import Any

import yaml

NOTE = "manifest captured from the live deployment at investigation time"


def _as_dict(obj: Any) -> dict[str, Any]:
    """Accept a kubernetes object or a plain dict."""
    if isinstance(obj, dict):
        return obj
    try:
        from kubernetes.client import ApiClient

        return ApiClient().sanitize_for_serialization(obj)
    except Exception:  # noqa: BLE001 - a shape we cannot read is "no manifest"
        return {}


def _labels(obj: dict[str, Any]) -> dict[str, str]:
    return ((obj.get("metadata") or {}).get("labels") or {}) or {}


def _name(obj: dict[str, Any]) -> str:
    return str((obj.get("metadata") or {}).get("name") or "")


def find_deployment(objects: list[Any], service: str) -> dict[str, Any] | None:
    """The Deployment for ``service`` in a collected list, by name or label."""
    candidates = [_as_dict(obj) for obj in objects or []]
    candidates = [obj for obj in candidates if obj.get("kind", "Deployment") == "Deployment"]
    for obj in candidates:
        if _name(obj) == service or _labels(obj).get("app.kubernetes.io/name") == service:
            return obj
    for obj in candidates:
        if (obj.get("spec") or {}).get("selector", {}).get("matchLabels", {}).get(
            "app.kubernetes.io/name"
        ) == service:
            return obj
    return None


def manifest_yaml(obj: dict[str, Any]) -> str:
    """Render the captured object back to YAML, with the noise removed."""
    clean = {key: value for key, value in obj.items() if key not in ("status", "apiVersion")}
    clean["apiVersion"] = obj.get("apiVersion") or "apps/v1"
    # `sanitize_for_serialization` drops `kind` (it is not a model attribute), and
    # a manifest without a kind re-applies nothing at all. Both fields are
    # required by the API server, so both are restored here.
    clean["kind"] = obj.get("kind") or "Deployment"
    metadata = dict(clean.get("metadata") or {})
    for key in (
        "resourceVersion",
        "uid",
        "creationTimestamp",
        "generation",
        "managedFields",
        "annotations",
    ):
        metadata.pop(key, None)
    clean["metadata"] = metadata
    return yaml.safe_dump(clean, sort_keys=False)


def _container(obj: dict[str, Any]) -> dict[str, Any]:
    spec = ((obj.get("spec") or {}).get("template") or {}).get("spec") or {}
    containers = spec.get("containers") or []
    return containers[0] if containers else {}


def image_parts(image: str) -> tuple[str, str]:
    """``repo:tag`` -> (repo, tag), leaving a digest alone."""
    if "@" in image:
        return image.split("@", 1)[0], image.split("@", 1)[1]
    if ":" in image.rsplit("/", 1)[-1]:
        repo, tag = image.rsplit(":", 1)
        return repo, tag
    return image, ""


def values_from_deployment(obj: dict[str, Any]) -> dict[str, Any]:
    """The subset of Helm values the change set diffs, read from the object.

    Only what the Deployment itself proves: the image and the resource limits.
    Anything else would be a guess dressed up as a captured value.
    """
    container = _container(obj)
    image = str(container.get("image") or "")
    repo, tag = image_parts(image)
    values: dict[str, Any] = {}
    if repo:
        values["image"] = {"repository": repo, "tag": tag}
    limits = ((container.get("resources") or {}).get("limits") or {})
    if limits:
        values["resources"] = {"limits": {str(k): str(v) for k, v in limits.items()}}
    return values


def capture(
    objects: list[Any],
    service: str,
    *,
    values: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Return ``(manifest_yaml, values)`` for the running revision.

    Empty manifest means the collector did not see the Deployment, and callers
    must leave the ledger row untouched rather than store a guess.
    """
    obj = find_deployment(objects, service)
    if obj is None:
        return "", values or {}
    manifest = manifest_yaml(obj)
    if not values:
        values = values_from_deployment(obj)
    return manifest, values
