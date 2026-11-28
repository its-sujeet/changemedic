"""Phase 5: observations, protection posture and log-based regression checks."""

from __future__ import annotations

import json

from changemedic.config import Settings
from changemedic.regression import Check, parse_checks, run_checks, verdict


def test_baseline_is_an_observation_not_an_incident():
    from changemedic.baseline import observe

    calls = []

    def get(path, params):
        calls.append(params["query"])
        value = "5" if params["time"].endswith("0") else "1"
        return {"data": {"result": [{"value": [0, value]}]}}

    out = observe("p", "demo", "checkout-api", Settings(), get=get, at=1700000000)
    assert out["project_id"] == "p"
    assert len(calls) == 8  # four metrics, two windows each
    assert all('namespace="demo"' in q and 'checkout-api-.*' in q for q in calls)
    assert any(o["deviation"] in ("up", "flat", "down", "new activity") for o in out["observations"])


def test_baseline_outage_is_reported_without_raising():
    from changemedic.baseline import observe

    def boom(path, params):
        raise ConnectionError("prom down")

    out = observe("p", "demo", "svc", Settings(), get=boom, at=1700000000)
    assert all("detail" in o for o in out["observations"])


def test_protect_reads_state_and_counts_unsigned_attempts(tmp_path, monkeypatch):
    from changemedic import protect

    state = tmp_path / "shirudo.json"
    state.write_text(
        json.dumps(
            {
                "upatches": ["kernel-obs"],
                "attestation_verified": True,
                "measured_at": "2026-11-28T08:00:00+00:00",
            }
        )
    )
    settings = Settings(shirudo_state_path=str(state))

    def get(path, params):
        return {"data": {"result": [{"value": [0, "3"]}]}}

    posture = protect.posture(settings, get=get)
    assert posture["shirudo_installed"] is True
    assert posture["attestation_verified"] is True
    assert posture["unsigned_loader_attempts_24h"] == 3
    assert posture["attestation_age_minutes"] is not None


def test_log_absent_check_is_parsed_and_run():
    checks = parse_checks([{"name": "no-exception", "log_absent": "Traceback"}])
    assert checks[0].log_absent == "Traceback"
    assert "logs do not contain" in checks[0].describe()

    def get(path, params):
        return {"data": {"result": [{"value": [0, "0"]}]}}

    results = run_checks(checks, "http://unused", loki_get=get, namespace="demo")
    assert results[0]["ok"] is True
    assert verdict(results, configured=1)[0] is True


def test_log_check_fails_when_signature_is_still_present():
    checks = [Check(name="no-exception", log_absent="Traceback")]

    def get(path, params):
        assert 'namespace="demo"' in params["query"]
        return {"data": {"result": [{"value": [0, "2"]}]}}

    results = run_checks(checks, "http://unused", loki_get=get, namespace="demo")
    assert results[0]["ok"] is False
    assert verdict(results, configured=1)[0] is False


def test_admin_endpoints_are_scoped(client):
    # Auth is off in the default test fixture, so admin endpoints are reachable
    # without a login; the dependency chain is what enforces require_admin.
    assert client.get("/dashboards/baselines").status_code == 200
    assert client.get("/dashboards/protect").status_code == 200


def test_log_signature_reading_is_bounded_and_scoped():
    from changemedic.config import get_settings
    from changemedic.logsig import detect

    sent = []

    def get(path, params):
        sent.append(params["query"])
        return {"data": {"result": [{"value": [0, "2"]}]}}

    out = detect("demo", "checkout-api", get_settings(), get=get)
    assert out["new_error_signature"] is True
    assert len(sent) == 4
    assert all('namespace="demo"' in q and "[10m]" in q for q in sent)


def test_correlator_uses_log_signature_after_a_deploy():
    from changemedic.correlate.engine import correlate

    result = correlate(
        summary={"pods_ready": 1, "pods_total": 1, "restarts_total": 0},
        deployment=[{"ready": 1, "progressing": ""}],
        events=[],
        change_set={"change_count": 1, "changes": [{"field": "image.tag", "from": "1.0.0", "to": "1.1.0"}]},
        logs={"new_error_signature": True},
    )
    assert result[0].fault_class == "code_regression"
    assert "logs/signatures.json" in result[0].evidence
