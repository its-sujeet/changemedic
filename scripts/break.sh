#!/usr/bin/env bash
# Apply a fault scenario to the demo workload, and report it to ChangeMedic.
#
#   ./scripts/break.sh s3-oom
#
# This delegates to ci-deploy.sh on purpose: a change that never reached the
# deployment ledger cannot be correlated (S3's "after 2 resource edits" comes
# from the diff against the last-good rendered values, not from the pod). One
# path for every change means the demo, CI and the evaluator all see the same
# ledger.
set -euo pipefail
cd "$(dirname "$0")/.."

SCENARIO="${1:?usage: break.sh <s1-image-pull|s2-crashloop|s3-oom|s4-readiness|s5-code-regression>}"
DEMO_NS="${CM_DEMO_NS:-demo}"
FILE="deploy/scenarios/${SCENARIO}.yaml"

[[ -f "$FILE" ]] || { echo "no such scenario: $FILE" >&2; exit 1; }

./scripts/ci-deploy.sh --namespace "$DEMO_NS" \
  -f deploy/scenarios/_downtime.yaml -f "$FILE"

# The rollout is expected to stall: that is the fault. Report the state, do not
# fail the script.
kubectl -n "$DEMO_NS" rollout status deploy/payments-api --timeout=10s || true
kubectl -n "$DEMO_NS" get pods -l app.kubernetes.io/name=payments-api
