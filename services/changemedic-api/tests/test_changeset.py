from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from changemedic.changeset import build_change_set, diff_values, flatten


@dataclass
class Row:
    helm_revision: int | None = 7
    image_tag: str = "1.0.0"
    image_digest: str = ""
    commit_sha: str = "9f2c1de"
    deployed_at: datetime = datetime(2026, 10, 28, 10, 10, tzinfo=UTC)


GOOD = {
    "image": {"tag": "1.0.0", "repository": "ghcr.io/acme/payments"},
    "resources": {"limits": {"memory": "256Mi", "cpu": "500m"}},
    "env": {"DB_URL": "postgresql://demo:demo@db:5432/payments", "FEE_BPS": "250"},
    "probes": {"readiness": {"path": "/readyz"}},
}

OOM = {
    **GOOD,
    "resources": {"limits": {"memory": "32Mi", "cpu": "500m"}},
}

CRASH = {**GOOD, "command": ["python", "-c", "import sys; sys.exit(1)"]}

REGRESSION = {**GOOD, "image": {"tag": "1.1.0", "repository": "ghcr.io/acme/payments"}}


def test_flatten_ignores_noise_keys():
    flat = flatten({"metadata": {"annotations": {"changemedic.io/values-hash": "abc"}}, "a": {"b": 1}})
    assert flat == {"a.b": 1}


def test_diff_detects_nested_memory_change():
    changes = diff_values(GOOD, OOM)
    assert len(changes) == 1
    assert changes[0].field == "resources.limits.memory"
    assert changes[0].from_value == "256Mi"
    assert changes[0].to_value == "32Mi"


def test_change_set_classifies_resources():
    result = build_change_set(
        last_good=Row(helm_revision=7),
        current=Row(helm_revision=8, deployed_at=datetime(2026, 10, 28, 10, 14, tzinfo=UTC)),
        last_good_values=GOOD,
        current_values=OOM,
    )
    assert result["resources_changed"] is True
    assert result["config_changed"] is False
    assert result["image_changed"] is False
    assert result["delta_minutes"] == 4.0
    assert result["last_good_revision"] == 7
    assert result["current_revision"] == 8


def test_change_set_detects_image_regression():
    result = build_change_set(
        last_good=Row(image_tag="1.0.0"),
        current=Row(image_tag="1.1.0"),
        last_good_values=GOOD,
        current_values=REGRESSION,
    )
    assert result["image_changed"] is True
    assert result["resources_changed"] is False
    assert result["changes"][0]["field"] == "image.tag"


def test_change_set_detects_bad_command():
    result = build_change_set(
        last_good=Row(),
        current=Row(),
        last_good_values=GOOD,
        current_values=CRASH,
    )
    assert result["changes"][0]["field"] == "command"


def test_no_last_good_degrades_explicitly():
    result = build_change_set(last_good=None, current=Row(), current_values=OOM)
    assert result["changes"] == []
    assert "no last-good" in result["reason"]


def test_no_deployment_degrades_explicitly():
    result = build_change_set(last_good=None, current=None)
    assert "no deployment" in result["reason"]


def test_unset_fields_are_reported_as_unset():
    changes = diff_values({"a": 1}, {"a": 1, "b": 2})
    assert changes[0].field == "b"
    assert changes[0].from_value == "<unset>"


def test_probe_and_config_classification():
    result = build_change_set(
        last_good=Row(),
        current=Row(),
        last_good_values=GOOD,
        current_values={
            **GOOD,
            "probes": {"readiness": {"path": "/readyz-missing"}},
            "env": {"DB_URL": "postgresql://demo:demo@db:5432/other", "FEE_BPS": "250"},
        },
    )
    assert result["probe_changed"] is True
    assert result["config_changed"] is True
    assert result["resources_changed"] is False


def test_default_fill_is_separated_from_real_edits():
    """`helm get values` (user values) vs `--all` must not look like 30 edits."""
    partial = {"resources": {"limits": {"memory": "256Mi"}}}
    full = {
        "resources": {"limits": {"memory": "32Mi", "cpu": "500m"}},
        "args": [],
        "command": [],
        "imagePullSecrets": [],
    }
    result = build_change_set(
        last_good=Row(),
        current=Row(),
        last_good_values=partial,
        current_values=full,
    )
    assert result["change_count"] == 5
    assert result["edited_count"] == 1
    assert result["edited"][0]["field"] == "resources.limits.memory"
    assert {c["field"] for c in result["added"]} == {
        "resources.limits.cpu",
        "args",
        "command",
        "imagePullSecrets",
    }
    assert result["removed"] == []
    assert result["resource_edits"] == [
        {"field": "resources.limits.memory", "from": "256Mi", "to": "32Mi"}
    ]


def test_oom_hypothesis_names_the_field_that_moved():
    from changemedic.correlate import correlate

    result = build_change_set(
        last_good=Row(), current=Row(), last_good_values=GOOD, current_values=OOM
    )
    hypotheses = correlate(
        summary={
            "pods_total": 1,
            "pods_ready": 0,
            "restarts_total": 3,
            "terminated_reasons": ["OOMKilled"],
        },
        deployment=[{"ready": 0, "progressing": "ProgressDeadlineExceeded"}],
        events=[],
        change_set=result,
    )
    top = hypotheses[0]
    assert top.fault_class == "oom_killed"
    assert "limits.memory 256Mi -> 32Mi" in top.statement
    assert "changeset.json#resource_edits" in top.evidence
