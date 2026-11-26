"""Offline patch authoring.

A model proposes a small unified diff for a known incident. It runs in a sandbox
copy of the source with no kubeconfig and no cloud credentials; the diff is
checked for path escapes, applied with ``git apply --check`` and must pass the
project's tests before the proposal is marked ``ready``. This module never
touches a cluster and never merges anything.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .ai import INSTRUCTION, context
from .config import Settings

_SAFE_PATH = re.compile(r"^(?!/)(?!.*\.\.)[A-Za-z0-9_./-]+$")


class Author(Protocol):
    def propose(self, instruction: str, payload: str) -> dict[str, Any]: ...


@dataclass
class FixtureAuthor:
    """Deterministic author for the shipped S5 fee-bug fixture and for tests."""

    diff: str
    model: str = "fixture"

    def propose(self, instruction: str, payload: str) -> dict[str, Any]:
        return {
            "model": self.model,
            "summary": "cap total charge at the configured maximum before the fee is applied",
            "diff": self.diff,
            "risk": "low",
        }


class HTTPAuthor:
    def __init__(self, settings: Settings):
        self.url = settings.ai_url.rstrip("/") + "/chat/completions"
        self.model = settings.ai_model
        self.key = settings.ai_key

    def propose(self, instruction: str, payload: str) -> dict[str, Any]:
        headers = {"content-type": "application/json"}
        if self.key:
            headers["authorization"] = f"Bearer {self.key}"
        response = httpx.post(
            self.url,
            headers=headers,
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {
                        "role": "system",
                        "content": INSTRUCTION
                        + "\nReturn a JSON object with model, summary, diff (a unified git diff), risk.",
                    },
                    {"role": "user", "content": payload},
                ],
                "response_format": {"type": "json_object"},
            },
            timeout=60.0,
        )
        response.raise_for_status()
        return json.loads(response.json()["choices"][0]["message"]["content"])


def validate_diff(diff: str) -> None:
    """Refuse anything that is not a small patch to a relative source file."""
    if not diff or "diff --git " not in diff:
        raise ValueError("proposal has no unified diff")
    if len(diff) > 200_000:
        raise ValueError("diff is too large to review")
    for line in diff.splitlines():
        if not line.startswith(("+++ ", "--- ")):
            continue
        path = line[4:].split("\t", 1)[0]
        if path == "/dev/null":
            continue
        if path.startswith("b/") or path.startswith("a/"):
            path = path[2:]
        if not _SAFE_PATH.match(path):
            raise ValueError(f"unsafe patch path: {path!r}")
    if "GIT binary patch" in diff:
        raise ValueError("binary patches are not accepted")


def propose(
    incident_id: str,
    *,
    author: Author,
    settings: Settings | None = None,
    db: Any = None,
) -> dict[str, Any]:
    """Build context, ask the author, validate and hash the result."""
    settings = settings or Settings()
    from changemedic.db import SessionLocal
    from changemedic.models import Incident

    own = db is None
    db = db or SessionLocal()
    try:
        incident = db.get(Incident, incident_id)
        if incident is None:
            raise LookupError(incident_id)
        payload = json.dumps(context(db, incident), sort_keys=True, default=str)
        payload = payload[: settings.ai_max_input_chars]
        answer = author.propose(INSTRUCTION, payload)
        diff = str(answer.get("diff") or "")
        validate_diff(diff)
        return {
            "incident_id": incident_id,
            "model": str(answer.get("model", "unknown")),
            "summary": str(answer.get("summary", ""))[:1000],
            "diff": diff,
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
            "risk": str(answer.get("risk", "high")),
            "status": "proposed",  # tests have not run yet
        }
    finally:
        if own:
            db.close()
