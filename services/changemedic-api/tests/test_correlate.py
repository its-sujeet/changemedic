from __future__ import annotations

from pathlib import Path

from changemedic.correlate import correlate, correlate_capsule

FIXTURE = Path(__file__).resolve().parents[3] / "e2e" / "fixtures" / "inc-oom-demo"


def test_oom_fixture_top_hypothesis_is_oom_killed():
    hypotheses = correlate_capsule(FIXTURE)
    assert hypotheses, "fixture capsule produced no hypothesis"
    top = hypotheses[0]
    assert top.fault_class == "oom_killed"
    assert top.confidence >= 0.8
    assert any(ref.startswith("summary.json") for ref in top.evidence)


def test_image_pull_beats_everything_else():
    hypotheses = correlate(
        summary={
            "pods_total": 1,
            "pods_ready": 0,
            "restarts_total": 0,
            "waiting_reasons": ["ImagePullBackOff"],
            "terminated_reasons": [],
        },
        deployment=[{"ready": 0, "progressing": "ProgressDeadlineExceeded"}],
        events=[{"reason": "Failed", "object": "Pod/x", "warning": True}],
    )
    assert hypotheses[0].fault_class == "image_pull"
    assert hypotheses[0].confidence == 0.92


def test_crash_loop_without_oom():
    hypotheses = correlate(
        summary={
            "pods_total": 1,
            "pods_ready": 0,
            "restarts_total": 6,
            "waiting_reasons": ["CrashLoopBackOff"],
            "terminated_reasons": ["Error"],
        },
        deployment=[],
        events=[{"reason": "BackOff", "object": "Pod/x", "warning": True}],
    )
    assert hypotheses[0].fault_class == "crash_loop"


def test_readiness_failure_when_running_but_never_ready():
    hypotheses = correlate(
        summary={
            "pods_total": 1,
            "pods_ready": 0,
            "restarts_total": 0,
            "waiting_reasons": [],
            "terminated_reasons": [],
        },
        deployment=[{"ready": 0, "progressing": "ProgressDeadlineExceeded"}],
        events=[{"reason": "Unhealthy", "object": "Pod/x", "warning": True}],
    )
    assert hypotheses[0].fault_class == "readiness_failure"


def test_code_regression_requires_healthy_pods_and_replay_errors():
    hypotheses = correlate(
        summary={
            "pods_total": 1,
            "pods_ready": 1,
            "restarts_total": 0,
            "waiting_reasons": [],
            "terminated_reasons": [],
        },
        deployment=[{"ready": 1, "progressing": "NewReplicaSetAvailable"}],
        events=[],
        change_set={"image_changed": True, "changes": [{"field": "image.tag"}]},
        metrics={"error_rate": 1.0},
    )
    assert hypotheses[0].fault_class == "code_regression"
    assert hypotheses[0].confidence == 0.78
    assert "changeset.json#image_changed" in hypotheses[0].evidence


def test_healthy_capsule_yields_no_hypothesis():
    assert (
        correlate(
            summary={
                "pods_total": 1,
                "pods_ready": 1,
                "restarts_total": 0,
                "waiting_reasons": [],
                "terminated_reasons": [],
            },
            deployment=[{"ready": 1, "progressing": "NewReplicaSetAvailable"}],
            events=[],
            metrics={"error_rate": 0.0},
        )
        == []
    )
