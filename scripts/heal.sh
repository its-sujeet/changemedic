#!/usr/bin/env bash
# Roll the demo workload back — the manual equivalent of the rollback_release
# remediation.
#
#   ./scripts/heal.sh                 # one revision back (the common case)
#   ./scripts/heal.sh --revision 72   # back to a named revision
#
# The rollback is reported to the ledger as `restored`: otherwise the newest
# ledger row stays the broken release and the *next* incident rolls back to it.
set -euo pipefail
cd "$(dirname "$0")/.."

DEMO_NS="${CM_DEMO_NS:-demo}"
TARGET=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --revision) TARGET=("$2"); shift 2 ;;
    -h|--help)  sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

helm history payments-api -n "$DEMO_NS" --max 5
helm rollback payments-api -n "$DEMO_NS" "${TARGET[@]}" --wait --timeout 2m
kubectl -n "$DEMO_NS" rollout status deploy/payments-api --timeout=90s

./scripts/report-deploy.sh --release payments-api --namespace "$DEMO_NS" \
  --status restored --deployed-by heal.sh
