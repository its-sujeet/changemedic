#!/usr/bin/env python3
"""P8 evaluation driver: run S1-S5 end to end and record what happened.

One scenario per loop, always from the same starting point:

    healthy release (reported to the ledger)  ->  fault deploy (reported)
      -> wait until the fault is visible in the cluster
      -> fire the Alertmanager webhook
      -> investigate -> reproduce -> remediate (approving when the policy asks)
      -> promotion gate

Every phase is timed and every result is written to ``--out`` as it is produced,
so an aborted run still leaves the completed rows behind. Nothing here is
judgement: the fault class, confidence, action and verdict are whatever the
service produced; the script only moves the clock forward and records it.

    .venv/bin/python scripts/evaluate.py --out /tmp/cmdev2/eval/results.json
"""

from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8080"
NAMESPACE = "demo"
SERVICE = "payments-api"
SELECTOR = f"app.kubernetes.io/name={SERVICE}"
CAPSULES = Path("/tmp/cmdev2/capsules")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def log(message: str) -> None:
    print(f"[{datetime.now(UTC).strftime('%H:%M:%S')}] {message}", flush=True)


def sh(args: list[str], *, timeout: int = 300, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=check
    )


def api(path: str, *, method: str = "GET", body: Any | None = None, timeout: int = 30) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={"content-type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else None


# -- cluster observation ------------------------------------------------------


def pods() -> list[dict[str, Any]]:
    result = sh(["kubectl", "-n", NAMESPACE, "get", "pods", "-l", SELECTOR, "-o", "json"], check=False)
    if result.returncode != 0:
        return []
    return json.loads(result.stdout).get("items") or []


def pod_state() -> dict[str, Any]:
    """A compact view of the workload, for the logs and for the wait loops."""
    items = pods()
    states = []
    for pod in items:
        for status in pod.get("status", {}).get("containerStatuses") or []:
            states.append(
                {
                    "pod": pod["metadata"]["name"],
                    "image": status.get("image", ""),
                    "ready": bool(status.get("ready")),
                    "restarts": int(status.get("restartCount") or 0),
                    "waiting": (status.get("state", {}).get("waiting") or {}).get("reason", ""),
                    "terminated": (
                        (status.get("lastState", {}).get("terminated") or {}).get("reason", "")
                    ),
                }
            )
    return {"pods": len(items), "containers": states}


def wait_for(
    label: str,
    predicate: Callable[[dict[str, Any]], bool],
    *,
    timeout: int = 180,
    interval: float = 3.0,
) -> dict[str, Any] | None:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        last = pod_state()
        try:
            if predicate(last):
                return last
        except Exception:  # noqa: BLE001 - an observation race is not a failure
            pass
        time.sleep(interval)
    log(f"    ! timed out waiting for {label}; last state {json.dumps(last)[:300]}")
    return None


def any_container(state: dict[str, Any], **wanted: Any) -> bool:
    return any(
        all(container.get(k) == v for k, v in wanted.items())
        for container in state.get("containers") or []
    )


# -- scenarios ----------------------------------------------------------------


@dataclass
class Scenario:
    key: str
    title: str
    faults: list[str]
    alert: str
    severity: str
    expect: str
    visible: Callable[[dict[str, Any]], bool] = field(repr=False)


SCENARIOS: list[Scenario] = [
    Scenario(
        key="s1",
        title="Image tag does not exist",
        faults=["deploy/scenarios/s1-image-pull.yaml"],
        alert="ImagePullFailing",
        severity="critical",
        expect="image_pull",
        visible=lambda s: any_container(
            s, waiting="ImagePullBackOff"
        ) or any_container(s, waiting="ErrImagePull"),
    ),
    Scenario(
        key="s2",
        title="Entrypoint exits 1",
        faults=["deploy/scenarios/s2-crashloop.yaml"],
        alert="PodCrashLooping",
        severity="critical",
        expect="crash_loop",
        visible=lambda s: any_container(s, waiting="CrashLoopBackOff"),
    ),
    Scenario(
        key="s3",
        title="Memory limit below the interpreter floor",
        faults=["deploy/scenarios/s3-oom.yaml"],
        alert="PodOOMKilled",
        severity="critical",
        expect="oom_killed",
        visible=lambda s: any_container(s, terminated="OOMKilled"),
    ),
    Scenario(
        key="s4",
        title="Readiness probe points at a missing path",
        faults=["deploy/scenarios/s4-readiness.yaml"],
        alert="ServiceHasNoEndpoints",
        severity="critical",
        expect="readiness_failure",
        # Running but never Ready: the state that makes the Service empty.
        visible=lambda s: bool(s.get("containers"))
        and all(not c["ready"] for c in s["containers"])
        and all(c["restarts"] == 0 for c in s["containers"]),
    ),
    Scenario(
        key="s5",
        title="Fee regression in a new image",
        faults=["deploy/scenarios/s5-code-regression.yaml"],
        alert="HighErrorRate",
        severity="critical",
        expect="code_regression",
        visible=lambda s: bool(s.get("containers"))
        and all(c["ready"] for c in s["containers"])
        and any("1.1.0" in c["image"] for c in s["containers"]),
    ),
]


# -- incident driving ---------------------------------------------------------


def fire(scenario: Scenario, run: str) -> list[str]:
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": scenario.alert,
                    "severity": scenario.severity,
                    "service": SERVICE,
                    "namespace": NAMESPACE,
                },
                "annotations": {"summary": scenario.title},
                "fingerprint": f"{run}-{scenario.key}",
            }
        ],
    }
    return api("/webhooks/alertmanager", method="POST", body=payload)["created"]


def detail(incident_id: str) -> dict[str, Any]:
    return api(f"/incidents/{incident_id}")


def stage(doc: dict[str, Any], number: int) -> dict[str, Any]:
    return next((s for s in doc.get("stages") or [] if s["stage"] == number), {})


def wait_stage(
    incident_id: str, number: int, *, done: tuple[str, ...], timeout: int = 300
) -> tuple[dict[str, Any], float]:
    started = time.time()
    deadline = started + timeout
    doc = detail(incident_id)
    while time.time() < deadline:
        doc = detail(incident_id)
        status = stage(doc, number).get("status")
        if status in done:
            return doc, round(time.time() - started, 1)
        time.sleep(3)
    return doc, round(time.time() - started, 1)


def run_scenario(scenario: Scenario, run: str) -> dict[str, Any]:
    row: dict[str, Any] = {
        "run": run,
        "key": scenario.key,
        "title": scenario.title,
        "expect": scenario.expect,
        "alert": scenario.alert,
        "started_at": now(),
    }
    log(f"== {scenario.key}: {scenario.title}")

    # 1. A healthy release, reported to the ledger, so "last good" is real.
    log("   healthy baseline")
    sh(["./scripts/ci-deploy.sh"], timeout=300)
    sh(
        ["kubectl", "-n", NAMESPACE, "rollout", "status", f"deploy/{SERVICE}", "--timeout=120s"],
        timeout=180,
        check=False,
    )
    healthy = wait_for("healthy baseline", lambda s: any_container(s, ready=True), timeout=120)
    if healthy is None:
        row["error"] = "baseline did not become healthy"
        return row

    # 2. The fault, also reported (image, revision, rendered values, manifest).
    log("   deploy the fault")
    args = ["./scripts/ci-deploy.sh", "-f", "deploy/scenarios/_downtime.yaml"]
    for overlay in scenario.faults:
        args += ["-f", overlay]
    sh(args, timeout=300)
    row["fault_visible"] = bool(wait_for(scenario.expect, scenario.visible, timeout=180))
    log(f"   fault visible={row['fault_visible']}")

    # 3. The alert a monitoring stack would have raised.
    created = fire(scenario, run)
    row["incident_id"] = created[0] if created else ""
    if not row["incident_id"]:
        row["error"] = "webhook created no incident"
        return row
    log(f"   incident {row['incident_id']}")

    # 4. Investigate (queued by the webhook).
    doc, seconds = wait_stage(row["incident_id"], 5, done=("done", "failed", "skipped"))
    row["investigate_seconds"] = seconds
    capsule = doc.get("capsule") or {}
    hypothesis = (capsule.get("hypotheses") or [{}])[0]
    row.update(
        {
            "status_after_investigate": doc.get("status"),
            "fault_class": doc.get("fault_class"),
            "confidence": doc.get("confidence"),
            "statement": hypothesis.get("statement"),
            "evidence": hypothesis.get("evidence"),
            "metrics_source": (capsule.get("metrics") or {}).get("source"),
            "metrics_error_rate": (capsule.get("metrics") or {}).get("error_rate"),
        }
    )
    log(f"   investigated: {row['fault_class']} ({row['confidence']})")

    # 5. Reproduce.
    api(f"/incidents/{row['incident_id']}/reproduce", method="POST")
    doc, seconds = wait_stage(row["incident_id"], 6, done=("done", "failed", "skipped"), timeout=420)
    reproduction = (doc.get("capsule") or {}).get("reproduction") or {}
    row.update(
        {
            "reproduce_seconds": seconds,
            "reproduction_status": reproduction.get("status"),
            "expected": reproduction.get("expected_fault_class"),
            "observed": reproduction.get("observed_fault_class"),
            "reproduction_detail": reproduction.get("detail"),
        }
    )
    log(f"   reproduce: {row['reproduction_status']} ({row['expected']} / {row['observed']})")

    # 6. Remediate; approve when the policy asks for a human.
    api(f"/incidents/{row['incident_id']}/remediate", method="POST")
    doc, seconds7 = wait_stage(
        row["incident_id"], 7, done=("done", "failed", "skipped", "pending")
    )
    row["remediation_stage"] = stage(doc, 7)
    approved = stage(doc, 7).get("status") == "pending"
    if approved:
        log("   awaiting approval -> approving")
        api(f"/incidents/{row['incident_id']}/apply", method="POST")
    doc, seconds8 = wait_stage(row["incident_id"], 8, done=("done", "failed"), timeout=420)
    # Read the capsule summary after stage 8: `record_remediation` writes it once
    # the verdict exists, not when the action is applied.
    remediation = (doc.get("capsule") or {}).get("remediation") or {}
    row["approved_by_operator"] = approved
    row.update(
        {
            "remediate_seconds": round(seconds7 + seconds8, 1),
            "decision": remediation.get("reason"),
            "action": remediation.get("action"),
            "final_status": doc.get("status"),
            "verified": doc.get("verified"),
            "action_detail": (remediation.get("detail") or "")[:300],
            "verify_detail": (stage(doc, 8).get("detail") or "")[:300],
            "metrics_detail": (capsule.get("metrics") or {}).get("detail"),
        }
    )
    log(f"   remediation: {row['action_detail']}")
    log(f"   verification: verified={row['verified']} {row['verify_detail']}")

    # 7. The promotion gate, run against the capsule on disk.
    capsule_dir = CAPSULES / row["incident_id"]
    gate = sh(["./scripts/gate.sh", str(capsule_dir)], check=False, timeout=120)
    row["gate_exit"] = gate.returncode
    row["gate"] = [line.strip() for line in gate.stdout.splitlines() if line.strip()]
    row["artifacts"] = (
        sum(1 for _ in capsule_dir.rglob("*") if _.is_file()) if capsule_dir.exists() else 0
    )
    row["finished_at"] = now()
    log(f"   gate exit={row['gate_exit']} ({row['gate'][-1] if row['gate'] else ''})")
    return row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/tmp/cmdev2/eval/results.json")
    parser.add_argument("--only", default="", help="comma separated scenario keys")
    parser.add_argument("--run", default=datetime.now(UTC).strftime("p8-%H%M"))
    args = parser.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wanted = [s for s in args.only.split(",") if s]
    scenarios = [s for s in SCENARIOS if not wanted or s.key in wanted]

    results: dict[str, Any] = {"run": args.run, "started_at": now(), "rows": []}
    if out.exists():
        # A previous run is resumed, not trusted: a corrupt file is a new run.
        with contextlib.suppress(json.JSONDecodeError):
            results = json.loads(out.read_text())
    results.setdefault("rows", [])

    for scenario in scenarios:
        try:
            row = run_scenario(scenario, args.run)
        except Exception as exc:  # noqa: BLE001 - a broken run is a recorded row
            row = {"key": scenario.key, "title": scenario.title, "error": f"{type(exc).__name__}: {exc}"}
            log(f"!! {scenario.key} aborted: {row['error']}")
            sh(["./scripts/heal.sh"], check=False, timeout=300)
        results["rows"] = [r for r in results["rows"] if r.get("key") != scenario.key]
        results["rows"].append(row)
        results["updated_at"] = now()
        out.write_text(json.dumps(results, indent=2) + "\n")

    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
