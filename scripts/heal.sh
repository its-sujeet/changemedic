#!/usr/bin/env bash
# Roll the demo workload back one revision (the manual equivalent of the
# rollback_release remediation).
set -euo pipefail
DEMO_NS="${CM_DEMO_NS:-demo}"

helm history payments-api -n "$DEMO_NS" --max 5
helm rollback payments-api -n "$DEMO_NS" --wait --timeout 2m
kubectl -n "$DEMO_NS" rollout status deploy/payments-api --timeout=90s
