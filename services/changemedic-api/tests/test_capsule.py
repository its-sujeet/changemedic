from __future__ import annotations

import json

import pytest

from changemedic.collectors.capsule import (
    Capsule,
    CapsuleError,
    build_capsule,
    redact_env,
)


def test_redaction_hides_credentials_but_keeps_shape():
    view = redact_env(
        {
            "DB_URL": "postgresql://demo:s3cret@db:5432/payments",
            "API_TOKEN": "ghp_example",
            "FEE_BPS": "250",
        }
    )
    assert view["DB_URL"]["redacted"] is True
    assert view["DB_URL"]["length"] == len("postgresql://demo:s3cret@db:5432/payments")
    assert "s3cret" not in json.dumps(view)
    assert view["API_TOKEN"]["redacted"] is True
    assert view["FEE_BPS"] == {"value": "250"}


def test_write_seal_verify_roundtrip(tmp_path):
    capsule = Capsule("inc-test-1", root=tmp_path)
    capsule.write_json("events.json", [{"reason": "OOMKilled"}])
    capsule.write_text("logs/pod-current.log", "startup version=1.1.0\n")
    manifest = capsule.seal()

    assert manifest.exists()
    ok, problems = capsule.verify()
    assert ok is True
    assert problems == []
    assert len(capsule.list_files()) == 2

    # manifest must not list itself
    assert "manifest.sha256" not in manifest.read_text()


def test_verify_detects_tampering(tmp_path):
    capsule = Capsule("inc-test-2", root=tmp_path)
    capsule.write_text("changeset.json", '{"image_changed": true}\n')
    capsule.seal()

    capsule.path("changeset.json").write_text('{"image_changed": false}\n')
    ok, problems = capsule.verify()
    assert ok is False
    assert any(p.startswith("modified: changeset.json") for p in problems)


def test_verify_detects_unlisted_file(tmp_path):
    capsule = Capsule("inc-test-3", root=tmp_path)
    capsule.write_text("a.txt", "x")
    capsule.seal()
    capsule.write_text("smuggled.txt", "y")

    ok, problems = capsule.verify()
    assert ok is False
    assert "unlisted: smuggled.txt" in problems


def test_verify_reports_missing_manifest(tmp_path):
    capsule = Capsule("inc-test-4", root=tmp_path)
    capsule.write_text("a.txt", "x")
    ok, problems = capsule.verify()
    assert ok is False
    assert problems == ["manifest.sha256 missing"]


def test_path_traversal_is_refused(tmp_path):
    capsule = Capsule("inc-test-5", root=tmp_path)
    with pytest.raises(CapsuleError):
        capsule.write_text("../../escape.txt", "nope")
    assert not (tmp_path.parent / "escape.txt").exists()


def test_build_capsule_skeleton(tmp_path):
    capsule = build_capsule(
        incident_id="inc-test-6",
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={"source": "alertmanager", "alert": "PaymentsApiDown"},
        root=tmp_path,
    )
    payload = json.loads((capsule.root / "capsule.json").read_text())
    assert payload["capsule_version"] == 1
    assert payload["reproduction"] == {"status": "not_attempted"}
    assert payload["verification"]["verified"] is False
    assert payload["integrity"]["manifest"] == "manifest.sha256"
    ok, problems = capsule.verify()
    assert ok, problems
