#!/usr/bin/env bash
# Deploy a release AND report it to ChangeMedic — the step CI performs.
#
#   ./scripts/ci-deploy.sh --release payments-api --chart deploy/charts/payments-api \
#       -f deploy/scenarios/s3-oom.yaml
#
# Reports: image tag + digest, helm revision, commit sha, and the rendered values
# document (so the change set can be computed without asking the cluster).
set -euo pipefail
cd "$(dirname "$0")/.."

CM_URL="${CM_URL:-http://localhost:8080}"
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
    -h|--help)     sed -n '2,8p' "$0"; exit 0 ;;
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
  --reset-values --force-conflicts "${VALUES[@]}"

DEPLOY_NAME="$(helm list -n "$NAMESPACE" -o json | python3 -c '
import json, sys
releases = json.load(sys.stdin) or []
target = sys.argv[1]
print(next((r["name"] for r in releases if r["name"] == target), target))
' "$RELEASE")"

# The Helm revision, not the Deployment's revision annotation: the ledger must
# point at the release a rollback would target.
HELM_REVISION="$(helm status "$RELEASE" -n "$NAMESPACE" -o json | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')"

state="$(kubectl -n "$NAMESPACE" get deploy "$DEPLOY_NAME" -o json | python3 -c '
import json, sys
d = json.load(sys.stdin)
c = d["spec"]["template"]["spec"]["containers"][0]
status = (d.get("status", {}).get("containerStatuses") or [{}])[0]
print(json.dumps({
    "image": c["image"],
    "digest": status.get("imageID", ""),
    "revision": int(sys.argv[1]),
}))
' "$HELM_REVISION")"

values_json="$(helm get values "$RELEASE" -n "$NAMESPACE" --all -o json 2>/dev/null || echo '{}')"
# The rendered objects, not the chart: stage 6 re-applies exactly these.
manifest_yaml="$(helm get manifest "$RELEASE" -n "$NAMESPACE" 2>/dev/null || echo '')"
commit="${GITHUB_SHA:-$(git rev-parse --short HEAD 2>/dev/null || echo unknown)}"
values_hash="$(printf '%s' "$values_json" | sha256sum | cut -d' ' -f1)"

payload="$(python3 - "$state" "$values_json" "$commit" "$values_hash" "$ENVIRONMENT" "$NAMESPACE" "$RELEASE" "$manifest_yaml" <<'PY'
import json, sys

state = json.loads(sys.argv[1])
values = json.loads(sys.argv[2]) if sys.argv[2].strip() else {}
print(json.dumps({
    "service": sys.argv[7],
    "namespace": sys.argv[6],
    "environment": sys.argv[5],
    "image": state["image"],
    "helm_revision": state["revision"],
    "commit_sha": sys.argv[3],
    "values_hash": sys.argv[4],
    "values": values,
    "manifest": sys.argv[8],
    "deployed_by": "ci-deploy.sh",
}))
PY
)"

echo "==> reporting to $CM_URL/webhooks/deploy"
curl -sf -X POST "$CM_URL/webhooks/deploy" -H 'content-type: application/json' -d "$payload" | python3 -m json.tool
