#!/usr/bin/env python3
"""Live evidence snapshot: cluster -> sealed capsule (P2 vertical slice).

    python scripts/snapshot.py --namespace demo --region check
    ./scripts/verify-capsule.sh data/capsules/<id>

This is the stage-2 collector wired end to end. It is deliberately runnable
outside the API so the artifact can be inspected while the pipeline is still
being built.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "services" / "changemedic-api"))

from kubernetes import client, config  # noqa: E402

from changemedic.collectors.capsule import build_capsule  # noqa: E402
from changemedic.collectors.k8s import (  # noqa: E402
    deployment_state,
    event_digest,
    pod_env,
    pod_inventory,
    summarise,
)


def load_clients() -> tuple[client.CoreV1Api, client.AppsV1Api]:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    return client.CoreV1Api(), client.AppsV1Api()


def collect_logs(core: client.CoreV1Api, namespace: str, pods, limit: int = 3) -> dict:
    written: list[dict] = []
    for pod in list(pods)[:limit]:
        name = pod.metadata.name
        for previous in (False, True):
            suffix = "previous" if previous else "current"
            try:
                text = core.read_namespaced_pod_log(
                    name, namespace, previous=previous, tail_lines=200
                )
            except client.ApiException:
                continue  # no previous instance, or container never started
            if not text:
                continue
            rel = f"logs/{name}-{suffix}.log"
            written.append({"pod": name, "variant": suffix, "path": rel, "lines": len(text.splitlines())})
    return {"files": written}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="demo")
    parser.add_argument("--service", default="payments-api")
    parser.add_argument("--label-selector", default="app.kubernetes.io/name=payments-api")
    parser.add_argument("--incident-id", default="")
    parser.add_argument("--data-dir", default="data/capsules")
    parser.add_argument("--severity", default="warning")
    args = parser.parse_args()

    core, apps = load_clients()

    pods = core.list_namespaced_pod(args.namespace, label_selector=args.label_selector).items
    events = core.list_namespaced_event(args.namespace).items
    deployments = apps.list_namespaced_deployment(args.namespace).items

    inventory = pod_inventory(pods)
    digest = event_digest(events)
    state = deployment_state(deployments)

    incident_id = args.incident_id or "inc-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    capsule = build_capsule(
        incident_id=incident_id,
        service=args.service,
        namespace=args.namespace,
        severity=args.severity,
        trigger={
            "source": "snapshot",
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        root=Path(args.data_dir),
    )

    capsule.write_json("pods.json", inventory)
    capsule.write_json("events.json", digest)
    capsule.write_json("deployment.json", state)
    capsule.write_json("config/env.json", pod_env(pods))
    capsule.write_json("summary.json", summarise(inventory, digest))
    capsule.write_json("logs/index.json", collect_logs(core, args.namespace, pods))
    capsule.seal()

    result = {
        "capsule": str(capsule.root),
        "incident_id": incident_id,
        "summary": summarise(inventory, digest),
        "files": len(capsule.list_files()),
        "verified": capsule.verify()[0],
    }
    print(json.dumps(result, indent=2))
    return 0 if result["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
