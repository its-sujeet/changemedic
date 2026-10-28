#!/usr/bin/env bash
# Start a local cluster. Minikube is only a convenience: ChangeMedic itself
# only needs a kubeconfig, so any cluster can be used via ./scripts/install.sh.
set -euo pipefail

PROFILE="${CM_PROFILE:-changemedic}"
CPUS="${CM_CPUS:-4}"
MEMORY="${CM_MEMORY:-6g}"
DRIVER="${CM_DRIVER:-docker}"

if ! command -v minikube >/dev/null 2>&1; then
  echo "minikube not found. Install it, or point KUBECONFIG at an existing cluster." >&2
  exit 1
fi

if minikube -p "$PROFILE" status --format='{{.Host}}' 2>/dev/null | grep -q Running; then
  echo "cluster '$PROFILE' already running"
else
  echo "starting minikube profile '$PROFILE' (${CPUS} cpu / ${MEMORY})"
  minikube start -p "$PROFILE" --driver="$DRIVER" --cpus="$CPUS" --memory="$MEMORY"
fi

kubectl config use-context "$PROFILE" >/dev/null
kubectl get nodes -o wide
