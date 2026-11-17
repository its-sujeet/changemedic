#!/usr/bin/env bash
# Install/upgrade ChangeMedic on any cluster.
#
#   ./scripts/install.sh                                   # local minikube
#   ./scripts/install.sh --kubeconfig ~/.kube/eks.yaml --storage-class gp2
#   ./scripts/install.sh --extra-namespace orders          # also operate in "orders"
set -euo pipefail
cd "$(dirname "$0")/.."

REGISTRY="${CM_REGISTRY:-ghcr.io/its-sujeet}"
API_TAG="${CM_API_TAG:-0.1.0}"
APP_TAG="${CM_APP_TAG:-1.0.0}"
DEMO_NS="${CM_DEMO_NS:-demo}"
CM_NS="${CM_NS:-changemedic}"
STORAGE_CLASS=""
# Namespaces beyond the demo workload that this install may act in. The guardrail
# list and the operator Role are rendered from the same set, so a project
# registered for one of them can be collected from and remediated without a
# cluster-admin change; anything outside it is refused by policy.
EXTRA_NS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --kubeconfig)      export KUBECONFIG="$2"; shift 2 ;;
    --storage-class)   STORAGE_CLASS="$2"; shift 2 ;;
    --registry)        REGISTRY="$2"; shift 2 ;;
    --extra-namespace) EXTRA_NS+=("$2"); shift 2 ;;
    -h|--help)       sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

NAMESPACES="$DEMO_NS"
for ns in ${EXTRA_NS[@]+"${EXTRA_NS[@]}"}; do
  NAMESPACES="$NAMESPACES,$ns"
done

kubectl create namespace "$DEMO_NS" --dry-run=client -o yaml | kubectl apply -f -
# The chart renders a Role and RoleBinding in every watched namespace; those
# applies fail if an extra namespace has not been created yet.
for ns in ${EXTRA_NS[@]+"${EXTRA_NS[@]}"}; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f -
done

echo "==> payments-api -> $DEMO_NS"
helm upgrade --install payments-api deploy/charts/payments-api \
  --namespace "$DEMO_NS" \
  --set image.repository="$REGISTRY/changemedic-payments-api" \
  --set image.tag="$APP_TAG" \
  --set image.pullPolicy=IfNotPresent \
  --wait --timeout 3m

echo "==> changemedic -> $CM_NS"
helm upgrade --install changemedic deploy/charts/changemedic \
  --namespace "$CM_NS" --create-namespace \
  --set image.repository="$REGISTRY/changemedic-api" \
  --set image.tag="$API_TAG" \
  --set image.pullPolicy=IfNotPresent \
  --set watched.namespace="$DEMO_NS" \
  --set "guard.allowedNamespaces={$NAMESPACES}" \
  --set "policies.guardrails.allowed_namespaces={$NAMESPACES}" \
  --set repro.image="$REGISTRY/changemedic-payments-api:$APP_TAG" \
  --set storage.storageClassName="$STORAGE_CLASS" \
  --wait --timeout 3m

echo
kubectl -n "$CM_NS" get deploy,svc,pvc
kubectl -n "$DEMO_NS" get deploy,svc
echo
echo "API: kubectl -n $CM_NS port-forward svc/changemedic 8080:80"
