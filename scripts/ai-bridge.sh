#!/usr/bin/env bash
# Wire ChangeMedic's advisory AI to the local OpenCode bridge.
#
# On this workstation:
#   /usr/local/bin/opencode2api --config /etc/opencode2api/config.json
#   listens on 127.0.0.1:10181 and exposes an OpenAI-compatible
#   /v1/chat/completions endpoint. The local key is `public` and the working
#   free model is `hy4-flash-free` (verified 2026-11-28).
#
# Local API (no tunnel):
#   CM_AI_ENABLED=true CM_AI_URL=http://127.0.0.1:10181/v1 \
#   CM_AI_KEY=public CM_AI_MODEL=hy4-flash-free <start changemedic>
#
# Production on EC2: this script opens a reverse SSH tunnel so the pod's
# http://127.0.0.1:10181/v1 resolves on the node. It does NOT store the key in
# Helm values: create Secret changemedic/ai-key with `key=public` and set
# ai.enabled=true, ai.url=http://127.0.0.1:10181/v1, ai.existingSecret=ai-key.
set -euo pipefail

INSTANCE="${1:-i-0df53b6329b83db77}"
REGION="${2:-ap-south-1}"
KEY="${3:-$HOME/.ssh/changemedic-k3s.pem}"

IP="$(aws ec2 describe-instances --instance-ids "$INSTANCE" --region "$REGION" \
  --query 'Reservations[].Instances[0].PublicIpAddress' --output text)"
[[ -n "$IP" && "$IP" != "None" ]] || { echo "instance has no public IP" >&2; exit 1; }

echo "reverse tunnel: remote 127.0.0.1:10181 -> local 127.0.0.1:10181 via $IP"
exec ssh -i "$KEY" -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
  -N -R 127.0.0.1:10181:127.0.0.1:10181 "ubuntu@$IP"
