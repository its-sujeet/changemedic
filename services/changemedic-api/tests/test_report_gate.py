from __future__ import annotations

import json
from pathlib import Path

from changemedic.collectors.capsule import Capsule, build_capsule
from changemedic.gate import evaluate
from changemedic.gate import main as gate_main
from changemedic.remediation import (
    ActionResult,
    RemediationPlan,
    VerificationResult,
    record_remediation,
)
from changemedic.report import render_markdown, write_report
from changemedic.reproduce import ReproductionResult, record_reproduction

PLAN = RemediationPlan(
    incident_id="inc-test-1",
    action="patch_resources",
    namespace="demo",
    service="payments-api",
    release="payments-api",
    target_revision=18,
    target_image="ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
    manifest="kind: Deployment\n",
    reason="policy autonomy=approve (mode=assist requires a human)",
    resource_limits={"memory": "256Mi"},
)

ACTION = ActionResult("applied", "patch_resources", "restored limits {'memory': '256Mi'}", "helm")

CHANGESET = {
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


def _capsule(tmp_path: Path, *, verify: bool = True) -> Path:
    capsule = build_capsule(
        incident_id="inc-test-1",
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={"source": "alertmanager", "alert": "PodCrashLooping", "at": "2026-10-30T19:56:14Z"},
        deployments={
            "last_good": {"helm_revision": 18, "image": "ghcr.io/acme/payments:1.0.0"},
            "current": {"helm_revision": 19, "image": "ghcr.io/acme/payments:1.0.0"},
        },
        change_set=CHANGESET,
        hypotheses=[
            {
                "rank": 1,
                "fault_class": "oom_killed",
                "confidence": 0.91,
                "statement": "Container killed for exceeding its memory limit after 2 resource edits",
                "evidence": ["summary.json#terminated_reasons", "changeset.json#resource_edits"],
            }
        ],
        root=tmp_path,
    )
    capsule.write_json("changeset.json", CHANGESET)
    capsule.write_json(
        "summary.json",
        {
            "pods_total": 2,
            "pods_ready": 1,
            "restarts_total": 3,
            "waiting_reasons": ["CrashLoopBackOff"],
            "terminated_reasons": ["OOMKilled"],
        },
    )
    capsule.write_json(
        "events.json",
        [
            {"reason": "BackOff", "warning": True, "object": "payments-api-1"},
            {"reason": "OOMKilling", "warning": True, "object": "payments-api-1"},
        ],
    )
    record_reproduction(
        capsule,
        ReproductionResult(
            status="confirmed",
            expected_fault_class="oom_killed",
            observed_fault_class="oom_killed",
            detail="oom_killed reproduced in cm-repro-test",
            namespace="cm-repro-test",
        ),
    )
    record_remediation(
        capsule,
        PLAN,
        ACTION,
        VerificationResult(verified=verify, detail="pods Ready" if verify else "fault still there"),
    )
    capsule.seal()
    return capsule.root


def test_report_contains_the_evidence_a_reviewer_needs(tmp_path):
    root = _capsule(tmp_path)
    text = render_markdown(
        root,
        stages=[{"stage": 1, "name": "trigger", "status": "done", "detail": "alertmanager"}],
        incident={"status": "resolved"},
    )

    assert "# Incident inc-test-1" in text
    assert "**oom_killed** (confidence 0.91)" in text
    assert "| resources.limits.memory | 256Mi | 32Mi |" in text
    assert "OOMKilled" in text
    assert "`changeset.json#resource_edits`" in text
    assert "oom_killed reproduced in cm-repro-test" in text
    assert "restored limits {'memory': '256Mi'}" in text
    assert "**verified**" in text
    assert "| 1 | trigger | done | alertmanager |" in text


def test_report_degrades_gracefully_without_later_stages(tmp_path):
    capsule = build_capsule(
        incident_id="inc-bare",
        service="payments-api",
        namespace="demo",
        severity="warning",
        trigger={"source": "manual"},
        root=tmp_path,
    )
    capsule.seal()

    text = render_markdown(capsule.root)
    assert "Not attempted." in text
    assert "No remediation recorded." in text
    assert "No field-level edits" in text
    assert "unclassified" in text


def test_write_report_persists_and_reseals(tmp_path):
    root = _capsule(tmp_path)
    path = write_report(root, incident={"status": "resolved"})
    assert path.name == "report.md"
    assert "# Incident inc-test-1" in path.read_text()

    ok, problems = Capsule("inc-test-1", root=tmp_path).verify()
    assert ok, problems
    assert "report.md" in (tmp_path / "inc-test-1" / "manifest.sha256").read_text()


def test_report_is_stable_across_renders(tmp_path):
    root = _capsule(tmp_path)
    first = render_markdown(root).split("_Rendered")[0]
    second = render_markdown(root).split("_Rendered")[0]
    assert first == second


# -- gate ---------------------------------------------------------------------


def test_gate_opens_on_a_verified_capsule(tmp_path):
    root = _capsule(tmp_path)
    result = evaluate(root)
    assert result.passed, result.render()
    assert "evidence integrity" in {c.name for c in result.checks}
    assert any("reproduced" in c.name and c.passed for c in result.checks)


def test_gate_blocks_an_unverified_fix(tmp_path):
    root = _capsule(tmp_path, verify=False)
    result = evaluate(root)
    assert not result.passed
    assert "fix verified" in {c.name for c in result.failures}


def test_gate_blocks_tampered_evidence(tmp_path):
    root = _capsule(tmp_path)
    changeset = root / "changeset.json"
    payload = json.loads(changeset.read_text())
    payload["edited"][0]["to"] = "512Mi"
    changeset.write_text(json.dumps(payload))

    result = evaluate(root)
    assert not result.passed
    integrity = next(c for c in result.checks if c.name == "evidence integrity")
    assert "modified: changeset.json" in integrity.detail


def test_gate_warns_but_does_not_block_when_reproduction_was_impossible(tmp_path):
    root = _capsule(tmp_path)
    capsule_json = root / "capsule.json"
    payload = json.loads(capsule_json.read_text())
    payload["reproduction"] = {"status": "blocked", "detail": "no captured manifest"}
    capsule_json.write_text(json.dumps(payload))
    Capsule("inc-test-1", root=tmp_path).seal()

    result = evaluate(root)
    assert result.passed, result.render()
    warning = next(c for c in result.checks if c.name == "fault reproduced")
    assert warning.passed is False
    assert warning.blocking is False


def test_gate_cli_exit_codes(tmp_path, capsys):
    root = _capsule(tmp_path)
    assert gate_main([str(root)]) == 0
    assert "gate: open" in capsys.readouterr().out

    (root / "summary.json").write_text("{}")
    assert gate_main([str(root)]) == 1
    assert "gate: blocked" in capsys.readouterr().out

    assert gate_main([str(tmp_path / "nope")]) == 2


def test_gate_json_output(tmp_path, capsys):
    root = _capsule(tmp_path)
    assert gate_main([str(root), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True
    assert payload["capsule"] == "inc-test-1"
