#!/usr/bin/env bash
# Install the opencode2api bridge ON the instance — no SSH tunnel.
#
#   sudo ./deploy/ai/install-bridge.sh
#   kubectl -n changemedic create secret generic ai-key --from-literal=key=<printed key>
#   helm upgrade changemedic deploy/charts/changemedic -n changemedic \
#     -f deploy/production/values.yaml --set ai.enabled=true \
#     --set ai.url=http://$(hostname -i):10181/v1 --set ai.existingSecret=ai-key \
#     --set ingress.host=<new-ip>.nip.io --set externalUrl=https://<new-ip>.nip.io ...
#
# The bridge binds 0.0.0.0 inside the node so pods can reach the node's private
# address. It is NOT in the EC2 security group's ingress list, so it is not
# reachable from the internet; only the node and its pods can call it.
#
# The bridge itself is upstream code (BSD/Apache per its repo), pinned by
# checksum. It uses the OpenCode anonymous free lane, so no upstream key is
# needed; free-tier rate limits still apply.
set -euo pipefail
cd "$(dirname "$0")/../.."

VERSION="${OC2API_VERSION:-v1.5.1}"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) GOARCH=amd64 ;;
  aarch64|arm64) GOARCH=arm64 ;;
  *) echo "unsupported arch: $ARCH" >&2; exit 1 ;;
esac

URL="https://github.com/jasonxu114514/opencode2api/releases/download/${VERSION}/opencode2api_${VERSION}_linux_${GOARCH}.tar.gz"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo "==> download + verify $VERSION ($GOARCH)"
curl -fsSL "$URL" -o "$WORK/bridge.tar.gz"
curl -fsSL "${URL}.sha256" -o "$WORK/bridge.sha256"
(cd "$WORK" && echo "$(awk '{print $1}' bridge.sha256)  bridge.tar.gz" | sha256sum -c -)
tar xzf "$WORK/bridge.tar.gz" -C "$WORK"
BIN="$(find "$WORK" -type f -name opencode2api -perm -u+x | head -1)"
[[ -n "$BIN" ]] || { echo "binary missing from release archive" >&2; exit 1; }

echo "==> install binary + config"
install -m 0755 "$BIN" /usr/local/bin/opencode2api
install -d -m 0755 /etc/opencode2api

LOCAL_KEY="$(openssl rand -hex 24)"
if [[ -f /etc/opencode2api/local.key ]]; then
  LOCAL_KEY="$(cat /etc/opencode2api/local.key)"
else
  printf '%s' "$LOCAL_KEY" > /etc/opencode2api/local.key
  chmod 600 /etc/opencode2api/local.key
fi
sed "s/LOCAL_KEY_PLACEHOLDER/$LOCAL_KEY/" deploy/ai/opencode2api.config.json \
  > /etc/opencode2api/config.json
chmod 600 /etc/opencode2api/config.json
# The gateway writes model catalog files beside the config on first start; they
# must be owned by the service user, so the unit deliberately runs as root.
install -m 0644 deploy/ai/opencode2api.service /etc/systemd/system/opencode2api.service

systemctl daemon-reload
systemctl enable --now opencode2api
sleep 3
systemctl is-active opencode2api

echo "==> smoke test"
curl -fsS http://127.0.0.1:10181/v1/models -H "Authorization: Bearer $LOCAL_KEY" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("models:", [m["id"] for m in d["data"]])'

echo
echo "    local key (store in Secret changemedic/ai-key): $LOCAL_KEY"
echo "    API:  http://127.0.0.1:10181/v1"
echo "    node: $(hostname -i)"
