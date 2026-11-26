#!/usr/bin/env bash
# Install ChangeMedic for real: Postgres, auth from a Secret, TLS, backups.
#
#   ./deploy/production/install.sh --host 13-202-78-239.nip.io
#   ./deploy/production/install.sh --host cm.example.com --acme-email me@example.com
#
# The images must already be in the node's containerd (values.yaml sets
# pullPolicy: Never and there is no registry credential on this account). On the
# node:
#
#   git clone https://github.com/its-sujeet/changemedic && cd changemedic
#   docker build -t ghcr.io/its-sujeet/changemedic-api:0.1.0 services/changemedic-api
#   docker build -t ghcr.io/its-sujeet/changemedic-payments-api:1.0.0 services/demo-payments-api
#   for i in ...; do docker save ghcr.io/... | sudo k3s ctr images import -; done
#
# Re-running the script is safe: secrets are only generated when missing, and the
# Helm release is upgraded in place.
set -euo pipefail
cd "$(dirname "$0")/../.."

HOST=""
ACME_EMAIL="ops@nip.io"
NAMESPACE="changemedic"
RELEASE="changemedic"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)       HOST="$2"; shift 2 ;;
    --acme-email) ACME_EMAIL="$2"; shift 2 ;;
    --namespace)  NAMESPACE="$2"; shift 2 ;;
    -h|--help)    sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

[[ -n "$HOST" ]] || { echo "--host is required (e.g. 13-202-78-239.nip.io)" >&2; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl is required" >&2; exit 1; }
command -v helm >/dev/null || { echo "helm is required" >&2; exit 1; }

echo "==> namespace $NAMESPACE"
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f - >/dev/null

# -- secrets ---------------------------------------------------------------
# `kubectl get secret >/dev/null` on a missing secret exits non-zero; that is the
# "generate it" branch. Nothing is ever printed twice: the password is shown once
# and lives in the Secret after that.
if ! kubectl -n "$NAMESPACE" get secret changemedic-auth >/dev/null 2>&1; then
  ADMIN_PASSWORD="$(openssl rand -base64 24 | tr -d '/+=' | head -c 24)"
  TOKEN_KEY="$(openssl rand -base64 32)"
  kubectl -n "$NAMESPACE" create secret generic changemedic-auth \
    --from-literal=admin-password="$ADMIN_PASSWORD" \
    --from-literal=token-encryption-key="$TOKEN_KEY" >/dev/null
  echo
  echo "    admin password: $ADMIN_PASSWORD"
  echo "    (stored in Secret $NAMESPACE/changemedic-auth; shown once)"
  echo
fi

if ! kubectl -n "$NAMESPACE" get secret changemedic-db >/dev/null 2>&1; then
  DB_PASSWORD="$(openssl rand -base64 24 | tr -d '/+=' | head -c 24)"
  kubectl -n "$NAMESPACE" create secret generic changemedic-db \
    --from-literal=password="$DB_PASSWORD" \
    --from-literal=url="postgresql+psycopg://changemedic:${DB_PASSWORD}@changemedic-postgres.${NAMESPACE}.svc:5432/changemedic" \
    >/dev/null
fi

echo "==> Postgres"
kubectl -n "$NAMESPACE" apply -f deploy/production/postgres.yaml
kubectl -n "$NAMESPACE" rollout status statefulset/changemedic-postgres --timeout=240s

echo "==> cert-manager and the issuer"
if ! kubectl get crd certificates.cert-manager.io >/dev/null 2>&1; then
  helm repo add jetstack https://charts.jetstack.io >/dev/null
  helm repo update >/dev/null
  helm upgrade --install cert-manager jetstack/cert-manager -n cert-manager \
    --create-namespace --set crds.enabled=true --wait --timeout 6m
fi
sed "s/ACME_EMAIL_PLACEHOLDER/$ACME_EMAIL/" deploy/production/cluster-issuer.yaml | kubectl apply -f -

echo "==> ChangeMedic"
helm upgrade --install "$RELEASE" deploy/charts/changemedic -n "$NAMESPACE" \
  -f deploy/production/values.yaml \
  --set ingress.host="$HOST" \
  --set externalUrl="https://$HOST" \
  --wait=false --timeout 6m
# Helm's --wait also waits for the backup PVC, which is deliberately
# WaitForFirstConsumer with local-path: no pod mounts it until the first CronJob
# run. Wait for the thing that actually has to serve traffic instead.
kubectl -n "$NAMESPACE" rollout status deploy/changemedic --timeout=300s

echo "==> certificate"
for _ in $(seq 1 60); do
  ready="$(kubectl -n "$NAMESPACE" get certificate changemedic-tls -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
  [[ "$ready" == "True" ]] && break
  sleep 5
done
kubectl -n "$NAMESPACE" get certificate changemedic-tls 2>/dev/null || true

# Grafana gets its own hostname and certificate. It is an operator tool, not the
# developer surface, so keeping it off the console host is deliberate.
GRAFANA_HOST="grafana-${HOST}"
sed "s/GRAFANA_HOST_PLACEHOLDER/$GRAFANA_HOST/g" deploy/production/grafana-ingress.yaml | kubectl apply -f - >/dev/null
for _ in $(seq 1 60); do
  ready="$(kubectl -n monitoring get certificate changemedic-grafana-tls -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
  [[ "$ready" == "True" ]] && break
  sleep 5
done
kubectl -n monitoring get certificate changemedic-grafana-tls 2>/dev/null || true

echo
kubectl -n "$NAMESPACE" get deploy,svc,ingress,pvc
echo
echo "    ChangeMedic: https://$HOST"
echo "    Grafana:     https://$GRAFANA_HOST"
