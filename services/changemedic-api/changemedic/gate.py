"""Promotion gate: is this capsule good enough to ship?

The gate is deliberately small and strict. A release may only be promoted when
its incident capsule says, in evidence, that the fault was understood and the fix
was observed working. Everything else — "investigated", "reproduced", "probably
fine" — is not a promotion.

It reads only the capsule directory, so the same check runs in CI, in the API and
on a reviewer's laptop.

    python -m changemedic.gate data/capsules/inc-2026...   # exit 1 when blocked
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .collectors.capsule import Capsule


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""
    blocking: bool = True


@dataclass
class GateResult:
    capsule: str
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks if c.blocking)

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if not c.passed and c.blocking]

    def as_dict(self) -> dict[str, Any]:
        return {
            "capsule": self.capsule,
            "passed": self.passed,
            "checks": [
                {"name": c.name, "passed": c.passed, "blocking": c.blocking, "detail": c.detail}
                for c in self.checks
            ],
        }

    def render(self) -> str:
        lines = [f"capsule: {self.capsule}"]
        for check in self.checks:
            mark = "PASS" if check.passed else ("FAIL" if check.blocking else "WARN")
            lines.append(f"  [{mark}] {check.name}" + (f": {check.detail}" if check.detail else ""))
        lines.append(f"gate: {'open' if self.passed else 'blocked'}")
        return "\n".join(lines)


def _load(root: Path) -> dict[str, Any] | None:
    path = root / "capsule.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return None


def evaluate(root: Path | str) -> GateResult:
    """Run every gate check against one capsule directory."""
    root = Path(root)
    result = GateResult(capsule=root.name)

    capsule = _load(root)
    if capsule is None:
        result.checks.append(Check("capsule.json readable", False, "missing or invalid JSON"))
        return result
    result.checks.append(Check("capsule.json readable", True, f"version {capsule.get('capsule_version')}"))

    integrity = Capsule(capsule.get("incident_id") or root.name, root=root.parent).verify()
    result.checks.append(
        Check(
            "evidence integrity",
            integrity[0],
            "; ".join(integrity[1]) if integrity[1] else "manifest.sha256 verified",
        )
    )

    hypotheses = capsule.get("hypotheses") or []
    top = hypotheses[0] if hypotheses else {}
    result.checks.append(
        Check(
            "fault class established",
            bool(top.get("fault_class")),
            f"{top.get('fault_class')} ({top.get('confidence')})" if top else "no hypothesis",
        )
    )

    reproduction = capsule.get("reproduction") or {}
    # Not every incident can be reproduced (no captured manifest, protected
    # namespace); that is a warning, not a block — verification is what decides.
    result.checks.append(
        Check(
            "fault reproduced",
            reproduction.get("status") == "confirmed",
            reproduction.get("detail") or reproduction.get("status", "not attempted"),
            blocking=False,
        )
    )

    verification = capsule.get("verification") or {}
    result.checks.append(
        Check(
            "fix verified",
            bool(verification.get("verified")),
            verification.get("status", "unknown"),
        )
    )

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decide whether a capsule may be promoted")
    parser.add_argument("capsule", type=Path, help="capsule directory")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if not args.capsule.is_dir():
        print(f"not a capsule directory: {args.capsule}", file=sys.stderr)
        return 2

    result = evaluate(args.capsule)
    print(json.dumps(result.as_dict(), indent=2) if args.json else result.render())
    return 0 if result.passed else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
