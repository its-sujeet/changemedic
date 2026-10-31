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

# --provenance=false --sbom=false: buildkit otherwise emits an OCI index with
# attestation manifests, and `minikube image load` installs that index under the
# tag. containerd then resolves the tag to the *attestation* manifest for the
# platform, so a freshly loaded image looks loaded and the pod still runs the old
# one. A plain single-platform image avoids the whole class of confusion.
BUILD_OPTS=(--provenance=false --sbom=false)

echo "==> changemedic-api:$API_TAG"
docker build "${BUILD_OPTS[@]}" -t "$REGISTRY/changemedic-api:$API_TAG" services/changemedic-api

echo "==> changemedic-payments-api:$APP_TAG (correct code)"
docker build "${BUILD_OPTS[@]}" -t "$REGISTRY/changemedic-payments-api:$APP_TAG" services/demo-payments-api

echo "==> changemedic-payments-api:$BUGGY_TAG (v1.1.0 regression snapshot)"
docker build "${BUILD_OPTS[@]}" \
  --build-arg VARIANT=v1.1.0 \
  --build-arg APP_VERSION="$BUGGY_TAG" \
  -t "$REGISTRY/changemedic-payments-api:$BUGGY_TAG" \
  services/demo-payments-api

if minikube -p "$PROFILE" status --format='{{.Host}}' 2>/dev/null | grep -q Running; then
  # Saved and loaded as a tarball rather than `minikube image load <ref>`: when
  # the tag already exists in the node, loading by reference leaves the old
  # image in place, so the next `kubectl delete pod` silently starts the build
  # from three commits ago. A tar import always writes the tag we just built.
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  for ref in \
    "$REGISTRY/changemedic-api:$API_TAG" \
    "$REGISTRY/changemedic-payments-api:$APP_TAG" \
    "$REGISTRY/changemedic-payments-api:$BUGGY_TAG"; do
    tar_path="$tmp/$(printf '%s' "$ref" | tr '/:' '__').tar"
    echo "==> loading $ref into minikube/$PROFILE"
    docker save "$ref" -o "$tar_path"
    minikube -p "$PROFILE" image load "$tar_path" >/dev/null
    rm -f "$tar_path"
  done
else
  echo "minikube profile '$PROFILE' not running; images left in the local daemon only"
fi
