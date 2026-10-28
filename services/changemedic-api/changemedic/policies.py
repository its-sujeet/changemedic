"""Policy loading and the autonomy decision.

The ladder (see docs/architecture.md):

  observe  -> no action is ever taken, regardless of policy
  assist   -> policy autonomy "auto" runs; "approve" waits for a human
  auto     -> every matched policy runs

A decision is always explained: ``Decision.reason`` is rendered into the report
so a reviewer can see why ChangeMedic acted, or why it did not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from .config import get_settings

Mode = Literal["observe", "assist", "auto"]
Autonomy = Literal["auto", "approve"]

_FALLBACK_PATH = Path("deploy/policies.yaml")


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Guardrails:
    allowed_namespaces: tuple[str, ...] = ("demo",)
    max_concurrent_remediations: int = 1
    require_verification: bool = True
    auto_revert_on_failed_verification: bool = True
    dry_run: bool = False


@dataclass(frozen=True)
class Policy:
    fault_class: str
    action: str
    autonomy: Autonomy
    description: str = ""
    constraints: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    action: str | None
    autonomy: Autonomy | None
    requires_approval: bool
    reason: str

    @property
    def status(self) -> str:
        """Value to write into the capsule's verification.fix block."""
        if not self.allowed:
            return "blocked"
        return "awaiting_approval" if self.requires_approval else "ready"


@dataclass(frozen=True)
class PolicySet:
    guardrails: Guardrails
    policies: tuple[Policy, ...]

    def for_fault(self, fault_class: str) -> Policy | None:
        for policy in self.policies:
            if policy.fault_class == fault_class:
                return policy
        return None

    def allows_namespace(self, namespace: str) -> bool:
        return namespace in self.guardrails.allowed_namespaces

    def decide(self, fault_class: str | None, mode: Mode, namespace: str) -> Decision:
        if mode == "observe":
            return Decision(False, None, None, False, "mode=observe: evidence only")
        if not self.allows_namespace(namespace):
            return Decision(
                False,
                None,
                None,
                False,
                f"namespace '{namespace}' is not in guardrails.allowed_namespaces",
            )
        if not fault_class:
            return Decision(False, None, None, False, "no fault class established")

        policy = self.for_fault(fault_class)
        if policy is None:
            return Decision(False, None, None, False, f"no policy for fault class '{fault_class}'")

        if mode == "auto":
            return Decision(True, policy.action, policy.autonomy, False, "mode=auto")
        if policy.autonomy == "auto":
            return Decision(True, policy.action, "auto", False, "policy autonomy=auto")
        return Decision(
            True,
            policy.action,
            "approve",
            True,
            f"policy autonomy=approve (mode={mode} requires a human)",
        )


def _require(mapping: dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise PolicyError(f"{where}: missing required key '{key}'")
    return mapping[key]


def parse_policies(document: dict[str, Any]) -> PolicySet:
    if not isinstance(document, dict):
        raise PolicyError("policy document must be a mapping")

    raw_guard = document.get("guardrails") or {}
    guard = Guardrails(
        allowed_namespaces=tuple(raw_guard.get("allowed_namespaces", ["demo"])),
        max_concurrent_remediations=int(raw_guard.get("max_concurrent_remediations", 1)),
        require_verification=bool(raw_guard.get("require_verification", True)),
        auto_revert_on_failed_verification=bool(
            raw_guard.get("auto_revert_on_failed_verification", True)
        ),
        dry_run=bool(raw_guard.get("dry_run", False)),
    )

    policies: list[Policy] = []
    for index, entry in enumerate(document.get("policies") or []):
        where = f"policies[{index}]"
        match = _require(entry, "match", where)
        fault_class = _require(match, "fault_class", f"{where}.match")
        autonomy = _require(entry, "autonomy", where)
        if autonomy not in ("auto", "approve"):
            raise PolicyError(f"{where}.autonomy must be 'auto' or 'approve', got {autonomy!r}")
        policies.append(
            Policy(
                fault_class=str(fault_class),
                action=str(_require(entry, "action", where)),
                autonomy=autonomy,
                description=str(entry.get("description", "")),
                constraints=dict(entry.get("constraints") or {}),
            )
        )

    return PolicySet(guardrails=guard, policies=tuple(policies))


def load_policies(path: Path | None = None) -> PolicySet:
    """Load policies from ``CM_POLICIES_PATH`` (or a repo checkout)."""
    candidate = path or get_settings().policies_path
    if not candidate.exists() and path is None and _FALLBACK_PATH.exists():
        candidate = _FALLBACK_PATH
    if not candidate.exists():
        raise PolicyError(f"policy file not found: {candidate}")
    return parse_policies(yaml.safe_load(candidate.read_text()) or {})
