#!/usr/bin/env bash
# Report the live state of a Helm release to ChangeMedic's deployment ledger.
#
#   ./scripts/report-deploy.sh --release payments-api --namespace demo \
#       [--status deployed|restored|failed] [--deployed-by ci-deploy.sh]
#
# The ledger is what makes a change attributable: the change set is the diff of
# the rendered values captured here against the last-good ones, so every change
# that reaches the cluster has to reach this endpoint, whoever made it. `--status
# restored` is for a rollback performed by hand (`scripts/heal.sh`): it marks the
# release being replaced as failed and itself as the new last-good, which is
# exactly what the control plane's own remediation records.
set -euo pipefail
cd "$(dirname "$0")/.."

CM_URL="${CM_URL:-http://localhost:8080}"
RELEASE="payments-api"
NAMESPACE="${CM_DEMO_NS:-demo}"
ENVIRONMENT="${CM_ENVIRONMENT:-staging}"
STATUS="deployed"
DEPLOYED_BY="report-deploy.sh"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --release)     RELEASE="$2"; shift 2 ;;
    --namespace)   NAMESPACE="$2"; shift 2 ;;
    --environment) ENVIRONMENT="$2"; shift 2 ;;
    --status)      STATUS="$2"; shift 2 ;;
    --deployed-by) DEPLOYED_BY="$2"; shift 2 ;;
    --url)         CM_URL="$2"; shift 2 ;;
    -h|--help)     sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

case "$STATUS" in
  deployed|restored|failed) ;;
  *) echo "unknown status: $STATUS (deployed|restored|failed)" >&2; exit 1 ;;
esac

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

payload="$(python3 - "$state" "$values_json" "$commit" "$values_hash" "$ENVIRONMENT" \
  "$NAMESPACE" "$RELEASE" "$manifest_yaml" "$STATUS" "$DEPLOYED_BY" <<'PY'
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
    "status": sys.argv[9],
    "deployed_by": sys.argv[10],
}))
PY
)"

echo "==> reporting $STATUS revision $HELM_REVISION to $CM_URL/webhooks/deploy"
# A large manifest in the payload is easy to get wrong with shell quoting; send
# it from a file and show the server's body when the POST fails, instead of
# piping an empty response into json.tool and hiding the real error.
payload_file="$(mktemp)"
printf '%s' "$payload" > "$payload_file"
code="$(curl -sS -o "$payload_file.out" -w '%{http_code}' -X POST "$CM_URL/webhooks/deploy" \
  -H 'content-type: application/json' --data-binary "@$payload_file")"
if [[ "$code" != 2* ]]; then
  echo "deploy report failed (HTTP $code):" >&2
  head -c 800 "$payload_file.out" >&2
  echo >&2
  rm -f "$payload_file" "$payload_file.out"
  exit 1
fi
python3 -m json.tool < "$payload_file.out"
rm -f "$payload_file" "$payload_file.out"
