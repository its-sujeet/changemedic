#!/usr/bin/env bash
# Drive the upstream Shirudo software-TPM quickstart and export a state file
# that ChangeMedic's Protect card can read. The EC2 node cannot be a Shirudo
# target without a patched kernel + TPM 2.0, so this runs the documented VM.
#
#   ./deploy/shirudo/quickstart.sh
#   ./deploy/shirudo/quickstart.sh --export /var/lib/shirudo/state.json
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# Build on disk: the VM bundle is several GB and /tmp is a small tmpfs here.
SHIRUDO_DIR="${SHIRUDO_DIR:-/var/tmp/shirudo}"
VM_NAME="${VM_NAME:-quickstart}"
EXPORT=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --export) EXPORT="$2"; shift 2 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

for tool in git make curl jq openssl swtpm tpm2_startup docker ssh; do
  command -v "$tool" >/dev/null || { echo "missing prerequisite: $tool" >&2; exit 1; }
done
[[ -r /dev/kvm ]] || { echo "/dev/kvm is required" >&2; exit 1; }

if [[ ! -d "$SHIRUDO_DIR" ]]; then
  git clone --depth 1 https://github.com/shirudo-dev/shirudo.git "$SHIRUDO_DIR"
fi
cd "$SHIRUDO_DIR"
export PATH="$PWD:$PWD/tools/shirudo-build:$PATH"
export TMPDIR="${TMPDIR:-/var/tmp/shirudo-tmp}"
mkdir -p "$TMPDIR"

echo "==> build shirudo"
make -j4 >/dev/null
make shirudo-build >/dev/null

echo "==> stage the test kernel + boot the VM"
testing/vm/kernel-artifact.sh fetch >/dev/null
# BUILD_CONTAINER=0 keeps the static helper links on the host disk; the
# default build container has a small /tmp quota here.
BUILD_CONTAINER=0 make -C testing vm VM_NAME="$VM_NAME" >/dev/null

echo "==> check target status"
VM_SSH_COMMAND='shirudo status --json' make -C testing vm-ssh VM_NAME="$VM_NAME"

echo "==> sign and load the safe fixture upatch"
KEYS="/tmp/shirudo-test-vm-private-$(id -u)/operator-keys/keys"
shirudo build testing/fixtures/basic.bpf.c --keys-dir "$KEYS" \
  --vmlinux vendor/linux/vmlinux.h -o basic.upatch
VM_SSH_COMMAND='cd /workspace/shirudo && shirudo upatch load basic.upatch' \
  make -C testing vm-ssh VM_NAME="$VM_NAME"

echo "==> attest with a fresh nonce"
NONCE="$(openssl rand -hex 32)"
VM_SSH_COMMAND="shirudo attest --nonce=$NONCE --output=/mnt/shirudo-out/ev.json" \
  make -C testing vm-ssh VM_NAME="$VM_NAME"
EV="build/test-vm/vms/$VM_NAME/result/ev.json"
shirudo attest verify --evidence="$EV" --nonce="$NONCE" \
  --ak-name="$(jq -r .ak.name "$EV")" --expect-chain="$(jq -r .register.value "$EV")"

if [[ -n "$EXPORT" ]]; then
  echo "==> export state for ChangeMedic"
  python3 - "$EV" "$EXPORT" <<'PY'
import json, sys
from datetime import UTC, datetime

evidence = json.load(open(sys.argv[1]))
state = {
    "upatches": ["basic"],
    "attestation_verified": True,
    "measured_at": datetime.now(UTC).isoformat(),
    "evidence_sha256": __import__("hashlib").sha256(open(sys.argv[1], "rb").read()).hexdigest(),
    "register": evidence.get("register", {}).get("value", ""),
}
with open(sys.argv[2], "w") as f:
    json.dump(state, f, indent=2)
print("wrote", sys.argv[2])
PY
fi

echo
echo "Shirudo VM: $VM_NAME (stop with: make -C testing vm-stop VM_NAME=$VM_NAME)"
