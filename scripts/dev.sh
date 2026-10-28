#!/usr/bin/env bash
# Port-forward the API and the demo service for local work.
set -euo pipefail
CM_NS="${CM_NS:-changemedic}"
DEMO_NS="${CM_DEMO_NS:-demo}"

cleanup() { kill $(jobs -p) 2>/dev/null || true; }
trap cleanup EXIT INT TERM

kubectl -n "$CM_NS" port-forward svc/changemedic 8080:80 >/dev/null 2>&1 &
kubectl -n "$DEMO_NS" port-forward svc/payments-api 8001:80 >/dev/null 2>&1 &
sleep 2

echo "ChangeMedic API : http://localhost:8080/docs"
echo "payments-api    : http://localhost:8001/healthz"
wait
