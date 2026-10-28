"""Incident Capsule: the on-disk evidence bundle.

A capsule is append-only and self-verifying:

  * every artifact is written through this class, so paths stay inside the
    capsule root (no traversal);
  * ``seal()`` writes ``manifest.sha256`` over every file;
  * ``verify()`` re-hashes and reports the first mismatch, which is what the
    report and the promotion gate consume.

The contract is documented in docs/capsule-schema.md.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import get_settings

CAPSULE_VERSION = 1
MANIFEST_NAME = "manifest.sha256"

# Values whose key looks like a credential are stored as a hash + length only.
SECRET_KEY = re.compile(r"(KEY|TOKEN|PASSWORD|PASSWD|SECRET|CREDENTIAL|DSN|_URL|^URL$)", re.I)


class CapsuleError(RuntimeError):
    pass


def redact_env(env: dict[str, str]) -> dict[str, Any]:
    """Return an env view safe to persist.

    Secret-looking keys keep only a short hash and the value length, which is
    enough to prove "the URL changed" without storing the URL.
    """
    out: dict[str, Any] = {}
    for key in sorted(env):
        value = env[key]
        if SECRET_KEY.search(key):
            out[key] = {
                "redacted": True,
                "length": len(value),
                "sha256_16": hashlib.sha256(value.encode()).hexdigest()[:16],
            }
        else:
            out[key] = {"value": value}
    return out


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Capsule:
    """Writer/reader for one incident directory."""

    def __init__(self, incident_id: str, root: Path | None = None) -> None:
        base = Path(root) if root is not None else get_settings().capsule_dir
        self.incident_id = incident_id
        self.root = (base / incident_id).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # -- paths ---------------------------------------------------------------

    def path(self, relative: str) -> Path:
        candidate = (self.root / relative).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise CapsuleError(f"path escapes capsule root: {relative}")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    # -- writers -------------------------------------------------------------

    def write_json(self, relative: str, payload: Any) -> Path:
        target = self.path(relative)
        target.write_text(json.dumps(payload, indent=2, sort_keys=False, default=str) + "\n")
        return target

    def append_jsonl(self, relative: str, payload: Any) -> Path:
        target = self.path(relative)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, default=str) + "\n")
        return target

    def write_text(self, relative: str, text: str) -> Path:
        target = self.path(relative)
        target.write_text(text)
        return target

    # -- readers -------------------------------------------------------------

    def read_json(self, relative: str) -> Any:
        return json.loads(self.path(relative).read_text())

    def list_files(self) -> list[str]:
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*")
            if p.is_file() and p.name != MANIFEST_NAME
        )

    # -- integrity -----------------------------------------------------------

    def seal(self) -> Path:
        lines = [f"{_sha256_file(self.path(rel))}  {rel}" for rel in self.list_files()]
        manifest = self.path(MANIFEST_NAME)
        manifest.write_text("\n".join(lines) + "\n")
        return manifest

    def verify(self) -> tuple[bool, list[str]]:
        """Return (ok, problems). Recomputes every hash in the manifest."""
        manifest = self.path(MANIFEST_NAME)
        if not manifest.exists():
            return False, ["manifest.sha256 missing"]

        problems: list[str] = []
        listed: set[str] = set()
        for line in manifest.read_text().splitlines():
            if not line.strip():
                continue
            expected, _, rel = line.partition("  ")
            listed.add(rel)
            target = self.path(rel)
            if not target.exists():
                problems.append(f"missing: {rel}")
            elif _sha256_file(target) != expected:
                problems.append(f"modified: {rel}")

        for rel in self.list_files():
            if rel not in listed:
                problems.append(f"unlisted: {rel}")
        return not problems, problems


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def build_capsule(
    *,
    incident_id: str,
    service: str,
    namespace: str,
    severity: str,
    trigger: dict[str, Any],
    deployments: dict[str, Any] | None = None,
    change_set: dict[str, Any] | None = None,
    evidence: dict[str, Any] | None = None,
    hypotheses: list[dict[str, Any]] | None = None,
    root: Path | None = None,
) -> Capsule:
    """Create the capsule skeleton (stages 1-5 of the pipeline)."""
    capsule = Capsule(incident_id, root=root)
    capsule.write_json(
        "capsule.json",
        {
            "capsule_version": CAPSULE_VERSION,
            "incident_id": incident_id,
            "created_at": utcnow_iso(),
            "severity": severity,
            "service": service,
            "namespace": namespace,
            "trigger": trigger,
            "deployments": deployments or {},
            "change_set": change_set or {},
            "evidence": evidence or {},
            "hypotheses": hypotheses or [],
            "reproduction": {"status": "not_attempted"},
            "verification": {"verified": False},
            "integrity": {"algorithm": "sha256", "manifest": MANIFEST_NAME},
        },
    )
    capsule.seal()
    return capsule
