#!/usr/bin/env bash
# Build all images, and load them into Minikube when it is the target.
# On EKS use CI: .github/workflows/ci.yml pushes the same tags to GHCR.
set -euo pipefail
cd "$(dirname "$0")/.."

REGISTRY="${CM_REGISTRY:-ghcr.io/its-sujeet}"
API_TAG="${CM_API_TAG:-0.1.0}"
APP_TAG="${CM_APP_TAG:-1.0.0}"
BUGGY_TAG="${CM_BUGGY_TAG:-1.1.0}"
PROFILE="${CM_PROFILE:-changemedic}"

echo "==> changemedic-api:$API_TAG"
docker build -t "$REGISTRY/changemedic-api:$API_TAG" services/changemedic-api

echo "==> changemedic-payments-api:$APP_TAG (correct code)"
docker build -t "$REGISTRY/changemedic-payments-api:$APP_TAG" services/demo-payments-api

echo "==> changemedic-payments-api:$BUGGY_TAG (v1.1.0 regression snapshot)"
docker build \
  --build-arg VARIANT=v1.1.0 \
  --build-arg APP_VERSION="$BUGGY_TAG" \
  -t "$REGISTRY/changemedic-payments-api:$BUGGY_TAG" \
  services/demo-payments-api

if minikube -p "$PROFILE" status --format='{{.Host}}' 2>/dev/null | grep -q Running; then
  for ref in \
    "$REGISTRY/changemedic-api:$API_TAG" \
    "$REGISTRY/changemedic-payments-api:$APP_TAG" \
    "$REGISTRY/changemedic-payments-api:$BUGGY_TAG"; do
    echo "==> loading $ref into minikube/$PROFILE"
    minikube -p "$PROFILE" image load "$ref"
  done
else
  echo "minikube profile '$PROFILE' not running; images left in the local daemon only"
fi
