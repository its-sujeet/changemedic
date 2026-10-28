#!/usr/bin/env bash
# Independently verify a capsule's integrity — no Python, no ChangeMedic.
#   ./scripts/verify-capsule.sh data/capsules/inc-20261028-101502-a1b2
set -euo pipefail

CAPSULE_DIR="${1:?usage: verify-capsule.sh <capsule-dir>}"
MANIFEST="$CAPSULE_DIR/manifest.sha256"

[[ -f "$MANIFEST" ]] || { echo "missing manifest: $MANIFEST" >&2; exit 1; }

cd "$CAPSULE_DIR"
if sha256sum -c --quiet manifest.sha256; then
  echo "OK  $(basename "$CAPSULE_DIR"): $(wc -l < manifest.sha256) files verified"
else
  echo "FAIL $(basename "$CAPSULE_DIR"): manifest mismatch" >&2
  exit 1
fi
