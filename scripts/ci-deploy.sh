#!/usr/bin/env bash
# Deploy a release AND report it to ChangeMedic — the step CI performs.
#
#   ./scripts/ci-deploy.sh --release payments-api --chart deploy/charts/payments-api \
#       -f deploy/scenarios/s3-oom.yaml
#
# The deploy and the report are separate on purpose: `report-deploy.sh` is the
# one path a change takes into the ledger, and it is also what `heal.sh` calls
# after a rollback (with --status restored).
set -euo pipefail
cd "$(dirname "$0")/.."

NAMESPACE="${CM_DEMO_NS:-demo}"
RELEASE="payments-api"
CHART="deploy/charts/payments-api"
VALUES=()
ENVIRONMENT="${CM_ENVIRONMENT:-staging}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --release)     RELEASE="$2"; shift 2 ;;
    --chart)       CHART="$2"; shift 2 ;;
    --namespace)   NAMESPACE="$2"; shift 2 ;;
    --environment) ENVIRONMENT="$2"; shift 2 ;;
    -f|--values)   VALUES+=(-f "$2"); shift 2 ;;
    --set)         VALUES+=(--set "$2"); shift 2 ;;
    -h|--help)     sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

echo "==> helm upgrade --install $RELEASE -> $NAMESPACE"
# --reset-values: a release must be fully described by the values passed here,
# otherwise `helm upgrade` silently carries the previous (possibly broken)
# values forward and the ledger records a config nobody chose.
# --force-conflicts: a remediation performed through the API records this
# client as a field owner; the next CI deploy must still be able to take over.
helm upgrade --install "$RELEASE" "$CHART" --namespace "$NAMESPACE" \
  --reset-values --server-side=true --force-conflicts "${VALUES[@]}"

./scripts/report-deploy.sh --release "$RELEASE" --namespace "$NAMESPACE" \
  --environment "$ENVIRONMENT" --deployed-by ci-deploy.sh
