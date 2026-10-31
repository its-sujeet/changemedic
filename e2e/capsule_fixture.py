#!/usr/bin/env python3
"""Build a capsule offline, for the CI gate to judge.

The gate job has no cluster, so it needs a capsule with a known verdict. This
script builds two from the real classes: one verified, one not. The CI job then
asserts the gate opens the first and blocks the second — the gate itself is the
thing under test, not a hard-coded "true".

    python e2e/capsule_fixture.py --out /tmp/capsules
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services" / "changemedic-api"))

from changemedic.collectors.capsule import build_capsule  # noqa: E402
from changemedic.remediation import (  # noqa: E402
    ActionResult,
    RemediationPlan,
    VerificationResult,
    record_remediation,
)
from changemedic.reproduce import ReproductionResult, record_reproduction  # noqa: E402

CHANGE_SET = {
    "resources_changed": True,
    "edited": [
        {"field": "resources.limits.memory", "from": "256Mi", "to": "32Mi"},
        {"field": "resources.requests.memory", "from": "64Mi", "to": "16Mi"},
    ],
    "added": [],
    "removed": [],
    "change_count": 2,
    "edited_count": 2,
}

HYPOTHESES = [
    {
        "rank": 1,
        "fault_class": "oom_killed",
        "confidence": 0.91,
        "statement": (
            "Container killed for exceeding its memory limit after 2 resource edits: "
            "limits.memory 256Mi -> 32Mi; requests.memory 64Mi -> 16Mi"
        ),
        "evidence": [
            "summary.json#terminated_reasons",
            "summary.json#restarts_total",
            "changeset.json#resource_edits",
        ],
    }
]

SUMMARY = {
    "pods_total": 2,
    "pods_ready": 1,
    "restarts_total": 3,
    "waiting_reasons": ["CrashLoopBackOff"],
    "terminated_reasons": ["OOMKilled"],
}


def build(out: Path, incident_id: str, *, verified: bool) -> Path:
    capsule = build_capsule(
        incident_id=incident_id,
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={
            "source": "alertmanager",
            "alert": "PodCrashLooping",
            "at": "2026-10-30T19:56:14Z",
        },
        deployments={
            "last_good": {
                "helm_revision": 18,
                "image": "ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
            },
            "current": {
                "helm_revision": 19,
                "image": "ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
            },
        },
        change_set=CHANGE_SET,
        hypotheses=HYPOTHESES,
        root=out,
    )
    capsule.write_json("changeset.json", CHANGE_SET)
    capsule.write_json("hypotheses.json", HYPOTHESES)
    capsule.write_json("summary.json", SUMMARY)
    capsule.write_json(
        "events.json",
        [
            {"reason": "BackOff", "warning": True, "object": "payments-api-6d9b859c94"},
            {"reason": "OOMKilling", "warning": True, "object": "payments-api-6d9b859c94"},
        ],
    )
    record_reproduction(
        capsule,
        ReproductionResult(
            status="confirmed",
            expected_fault_class="oom_killed",
            observed_fault_class="oom_killed",
            detail=f"oom_killed reproduced in cm-repro-{incident_id[-4:]}",
            namespace=f"cm-repro-{incident_id[-4:]}",
        ),
    )
    plan = RemediationPlan(
        incident_id=incident_id,
        action="patch_resources",
        namespace="demo",
        service="payments-api",
        release="payments-api",
        target_revision=18,
        target_image="ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
        manifest="",
        reason="policy autonomy=approve (mode=assist requires a human)",
        resource_limits={"memory": "256Mi"},
    )
    record_remediation(
        capsule,
        plan,
        ActionResult(
            "applied",
            "patch_resources",
            "helm rollback payments-api -> revision 18",
            "helm",
        ),
        VerificationResult(
            verified=verified,
            detail="pods Ready, no failure signature observed"
            if verified
            else "fault still observable after remediation: oom_killed",
        ),
    )
    capsule.seal()
    return capsule.root


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="/tmp/changemedic-capsules")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    verified = build(out, "inc-20261030-200307-8d81", verified=True)
    unverified = build(out, "inc-20261030-200308-aaaa", verified=False)
    print(
        json.dumps(
            {"verified": str(verified), "unverified": str(unverified)},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
