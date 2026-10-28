#!/usr/bin/env bash
# Apply a fault scenario to the demo workload.
#   ./scripts/break.sh s3-oom
set -euo pipefail
cd "$(dirname "$0")/.."

SCENARIO="${1:?usage: break.sh <s1-image-pull|s2-crashloop|s3-oom|s4-readiness|s5-code-regression>}"
DEMO_NS="${CM_DEMO_NS:-demo}"
FILE="deploy/scenarios/${SCENARIO}.yaml"

[[ -f "$FILE" ]] || { echo "no such scenario: $FILE" >&2; exit 1; }

helm upgrade payments-api deploy/charts/payments-api \
  --namespace "$DEMO_NS" \
  --reuse-values \
  -f deploy/scenarios/_downtime.yaml \
  -f "$FILE"
echo "applied $FILE"
kubectl -n "$DEMO_NS" rollout status deploy/payments-api --timeout=10s || true
kubectl -n "$DEMO_NS" get pods -l app.kubernetes.io/name=payments-api
