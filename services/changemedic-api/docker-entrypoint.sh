#!/bin/sh
# Build an in-cluster kubeconfig for helm/kubectl from the projected
# ServiceAccount token. Re-run on container start; rotate by restart.
set -eu

SA_DIR=/var/run/secrets/kubernetes.io/serviceaccount

if [ -f "$SA_DIR/token" ] && [ -n "${KUBERNETES_SERVICE_HOST:-}" ]; then
  TOKEN="$(cat "$SA_DIR/token")"
  cat > "${KUBECONFIG:-/tmp/kubeconfig}" <<EOF
apiVersion: v1
kind: Config
clusters:
- name: in-cluster
  cluster:
    server: https://${KUBERNETES_SERVICE_HOST}:${KUBERNETES_SERVICE_PORT}
    certificate-authority: ${SA_DIR}/ca.crt
contexts:
- name: in-cluster
  context:
    cluster: in-cluster
    user: serviceaccount
current-context: in-cluster
users:
- name: serviceaccount
  user:
    token: ${TOKEN}
EOF
  export KUBECONFIG="${KUBECONFIG:-/tmp/kubeconfig}"
  echo "kubeconfig written to $KUBECONFIG"
fi

exec "$@"
