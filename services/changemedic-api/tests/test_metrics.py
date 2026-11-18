from __future__ import annotations

import json
from pathlib import Path

from changemedic.collectors.capsule import build_capsule
from changemedic.config import Settings
from changemedic.correlate.engine import correlate_capsule
from changemedic.metrics import (
    collect,
    probe_reading,
    prometheus_reading,
    reading,
    record_metrics,
    unavailable,
)

HEALTHY = {"pods_total": 1, "pods_ready": 1, "restarts_total": 0, "waiting_reasons": []}
BROKEN = {"pods_total": 1, "pods_ready": 0, "restarts_total": 2, "waiting_reasons": ["CrashLoopBackOff"]}


def _replay(error_rate: float = 0.35) -> dict:
    total = 20
    errors = round(error_rate * total)
    return {
        "total": total,
        "errors": errors,
        "error_rate": errors / total,
        "p95_ms": 12.4,
        "mean_ms": 4.2,
        "status_counts": {"200": total - errors, "500": errors},
        "first_error_body": '{"detail":"total exceeds configured limit"}',
    }


# -- probe --------------------------------------------------------------------


def test_probe_reading_measures_the_replay_it_ran():
    seen = {}

    def fetch():
        seen["called"] = True
        return _replay(0.35)

    result = probe_reading("demo", "payments-api", restarts=2, fetch=fetch)

    assert seen["called"] is True
    assert result["source"] == "probe"
    assert result["requests"] == 20
    assert result["errors"] == 7
    assert result["error_rate"] == 0.35
    assert result["p95_ms"] == 12.4
    assert result["restarts"] == 2
    assert result["status_counts"] == {"200": 13, "500": 7}
    assert "payments-api/demo" in result["detail"]


def test_probe_defaults_match_what_reproduction_replays():
    """Same request count and amount as stage 6/8, or before/after is not a delta."""
    from changemedic.projects import DEMO_PROBE, parse_probe
    from changemedic.reproduce import ReproductionPlan, plan_reproduction

    class Incident:
        id = "inc-1"
        service = "payments-api"
        namespace = "demo"
        fault_class = "code_regression"

    class Current:
        namespace = "demo"
        manifest_yaml = "kind: Deployment\nmetadata:\n  name: payments-api\n"

    plan = plan_reproduction(
        incident=Incident(),
        current=Current(),
        settings=Settings(),
        probe=parse_probe(DEMO_PROBE),
    )
    assert plan.replay is not None
    # The count and the body come from the probe, so the console's "× 20" is
    # what actually runs.
    assert plan.replay["requests"] == 20
    assert plan.replay["body"] == {"amount": 5000}
    assert isinstance(plan, ReproductionPlan)


# -- prometheus ---------------------------------------------------------------


def _prom(series: dict[str, float | None]):
    def get(path: str, params: dict[str, str]):
        assert path == "/api/v1/query"
        query = params["query"]
        for needle, value in series.items():
            if needle not in query:
                continue
            # The error-rate expression contains the plain request-rate
            # expression as its denominator; only a 5xx needle may answer it.
            if 'status=~"5.."' in query and 'status=~"5.."' not in needle:
                continue
            if needle in query:
                return {"data": {"result": [] if value is None else [{"value": [0, str(value)]}]}}
        return {"data": {"result": []}}

    return get


def test_prometheus_reading_maps_series_onto_the_reading_shape():
    get = _prom(
        {
            # The numerator is matched first: the denominator string is a
            # substring of the error-rate expression.
            "status=~\"5..\"": 0.25,
            'sum(rate(http_requests_total{namespace="demo",pod=~"payments-api-.*"}[5m]))': 4.0,
            "histogram_quantile": 0.042,
            "container_memory_working_set_bytes": 41_000_000.0,
        }
    )
    result = prometheus_reading("http://prom:9090", "demo", "payments-api", get=get, restarts=1)

    assert result is not None
    assert result["source"] == "prometheus"
    assert result["error_rate"] == 0.25
    assert result["p95_ms"] == 42.0
    assert result["memory_working_set_bytes"] == 41_000_000.0
    assert result["window_seconds"] == 300
    assert result["restarts"] == 1


def test_prometheus_without_series_is_not_a_measurement():
    assert prometheus_reading("http://prom:9090", "demo", "payments-api", get=_prom({})) is None


def test_prometheus_with_traffic_and_no_failures_reads_as_a_zero_error_rate():
    """A healthy service has no 5xx series at all; that is 0%, not "no data".

    Reading it as unmeasurable is what made stage 8 unable to certify a correct
    rollback: the fault *was* gone, and the check called the fix unverifiable.
    """
    get = _prom(
        {
            'sum(rate(http_requests_total{namespace="demo",pod=~"payments-api-.*"}[5m]))': 4.0,
        }
    )
    result = prometheus_reading("http://prom:9090", "demo", "payments-api", get=get)
    assert result is not None
    assert result["error_rate"] == 0.0
    assert result["requests_per_second"] == 4.0


# -- selection ----------------------------------------------------------------


def test_auto_prefers_prometheus_and_never_touches_the_service():
    def fetch():  # pragma: no cover - must not run
        raise AssertionError("probe should not run when Prometheus answered")

    result = collect(
        "demo",
        "payments-api",
        summary=HEALTHY,
        settings=Settings(metrics_source="auto"),
        prom_get=_prom(
            {
                "status=~\"5..\"": 0.0,
                'sum(rate(http_requests_total{namespace="demo",pod=~"payments-api-.*"}[5m]))': 3.0,
            }
        ),
        fetch=fetch,
    )
    assert result["source"] == "prometheus"


def test_auto_falls_back_to_the_probe_when_prometheus_has_nothing():
    result = collect(
        "demo",
        "payments-api",
        summary=HEALTHY,
        settings=Settings(metrics_source="auto"),
        prom_get=_prom({}),
        fetch=lambda: _replay(0.4),
    )
    assert result["source"] == "probe"
    assert result["error_rate"] == 0.4


def test_auto_does_not_replay_a_service_that_is_not_serving():
    result = collect(
        "demo",
        "payments-api",
        summary=BROKEN,
        settings=Settings(metrics_source="auto"),
        prom_get=_prom({}),
        fetch=lambda: pytest_fail("a replay against a CrashLooping pod measures the rollout"),
    )
    assert result["source"] == "unavailable"
    assert result["error_rate"] is None
    assert "CrashLoopBackOff" in result["detail"]


def test_explicit_prometheus_does_not_silently_use_the_probe():
    result = collect(
        "demo",
        "payments-api",
        summary=HEALTHY,
        settings=Settings(metrics_source="prometheus", prometheus_url="http://prom:9090"),
        prom_get=_prom({}),
        fetch=lambda: pytest_fail("source=prometheus must not probe"),
    )
    assert result["source"] == "unavailable"
    assert "Prometheus" in result["detail"]


def test_metrics_can_be_disabled_and_says_so():
    result = collect("demo", "payments-api", settings=Settings(metrics_source="none"))
    assert result["source"] == "unavailable"
    assert "disabled" in result["detail"]


def test_probe_failure_is_recorded_not_raised():
    def fetch():
        raise RuntimeError("port-forward exited before the tunnel opened")

    result = collect(
        "demo", "payments-api", summary=HEALTHY, settings=Settings(metrics_source="probe"), fetch=fetch
    )
    assert result["source"] == "unavailable"
    assert "port-forward" in result["detail"]


def pytest_fail(message: str):
    raise AssertionError(message)


# -- capsule ------------------------------------------------------------------


def _capsule(tmp_path: Path):
    return build_capsule(
        incident_id="inc-metrics-1",
        service="payments-api",
        namespace="demo",
        severity="critical",
        trigger={"source": "manual"},
        change_set={"image_changed": True, "changes": [{"field": "image.tag", "from": "a", "to": "b"}]},
        hypotheses=[],
        root=tmp_path,
    )


def test_record_metrics_writes_the_files_the_schema_names(tmp_path):
    capsule = _capsule(tmp_path)
    record_metrics(capsule, reading(source="probe", error_rate=0.5, requests=20, errors=10, p95_ms=11.0))
    capsule.seal()

    root = capsule.root
    assert json.loads((root / "metrics/error_rate.json").read_text())["error_rate"] == 0.5
    assert json.loads((root / "metrics/p95_latency.json").read_text())["p95_ms"] == 11.0
    assert json.loads((root / "metrics/restarts.json").read_text())["restarts"] == 0
    assert (root / "metrics/memory_working_set.json").exists()

    payload = json.loads((root / "capsule.json").read_text())
    assert payload["metrics"]["source"] == "probe"
    assert payload["metrics"]["artifact"] == "metrics/reading.json"

    ok, problems = capsule.verify()
    assert ok, problems


def test_record_metrics_without_a_reading_records_the_hole(tmp_path):
    capsule = _capsule(tmp_path)
    record_metrics(capsule, {})

    payload = json.loads((capsule.root / "capsule.json").read_text())
    assert payload["metrics"]["source"] == "unavailable"
    assert payload["metrics"]["error_rate"] is None


def test_capsule_metrics_let_the_correlator_fire_offline(tmp_path):
    """A reviewer with the capsule and no cluster can still get the hypothesis."""
    capsule = _capsule(tmp_path)
    capsule.write_json("summary.json", HEALTHY)
    capsule.write_json("deployment.json", [{"ready": 1, "progressing": "NewReplicaSetAvailable"}])
    capsule.write_json("events.json", [])
    record_metrics(capsule, probe_reading("demo", "payments-api", fetch=lambda: _replay(0.35)))
    capsule.seal()

    hypotheses = correlate_capsule(capsule.root)
    assert hypotheses[0].fault_class == "code_regression"
    assert hypotheses[0].confidence == 0.78
    assert "metrics/error_rate.json" in hypotheses[0].evidence


def test_an_unmeasured_capsule_cannot_produce_a_code_regression(tmp_path):
    capsule = _capsule(tmp_path)
    capsule.write_json("summary.json", HEALTHY)
    capsule.write_json("deployment.json", [{"ready": 1, "progressing": "NewReplicaSetAvailable"}])
    capsule.write_json("events.json", [])
    record_metrics(capsule, unavailable("Prometheus at http://prom:9090 had no error-rate series"))
    capsule.seal()

    assert correlate_capsule(capsule.root) == []
