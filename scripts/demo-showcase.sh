#!/usr/bin/env bash
# Run the live ChangeMedic showcase on EC2.
#
#   ./scripts/demo-showcase.sh --all       # prepare the node, then create+resolve a fault
#   ./scripts/demo-showcase.sh --prepare   # only start/repoint TLS if the IP changed
#   ./scripts/demo-showcase.sh --fault     # assume the stack is ready; run the fault chain
#   ./scripts/demo-showcase.sh --client   # create a client account and print the portal URL
#   ./scripts/demo-showcase.sh --cleanup   # stop the instance and kill port-forwards
#
# Env overrides: INSTANCE, REGION, KEY_PATH, SG, SUBNET, HOST (if TLS was already fixed).
set -euo pipefail
cd "$(dirname "$0")/.."

REGION="${REGION:-ap-south-1}"
INSTANCE="${INSTANCE:-i-0e44fbb32a2c4d8da}"
KEY_PATH="${KEY_PATH:-$HOME/.ssh/changemedic-k3s.pem}"
SG="${SG:-sg-0df10276733972aae}"
export KUBECONFIG="${KUBECONFIG:-/tmp/cm-k3s.yaml}"
WORK="${WORK:-/tmp/demo-showcase}"
mkdir -p "$WORK"
JAR="$WORK/admin.jar"
PF_PIDS=""

DO_PREPARE=0
DO_FAULT=0
DO_CLIENT=0
DO_CLEANUP=0
if [[ $# -eq 0 ]]; then DO_PREPARE=1; DO_FAULT=1; fi
while [[ $# -gt 0 ]]; do
  case "$1" in
    --all|--prepare+fault) DO_PREPARE=1; DO_FAULT=1; shift ;;
    --prepare) DO_PREPARE=1; shift ;;
    --fault) DO_FAULT=1; shift ;;
    --client) DO_CLIENT=1; shift ;;
    --cleanup) DO_CLEANUP=1; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

log()  { printf '\n== %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
die()  { printf 'FAIL %s\n' "$*" >&2; exit 1; }

# The workstation clock drifts ahead in this setup, which makes AWS reject
# every signature with "Signature not yet current". Fix it before any call.
GMT="$(curl -sI -m 10 https://aws.amazon.com | grep -i '^date:' | sed 's/^[Dd]ate: //' | tr -d '\r')"
[[ -n "$GMT" ]] && sudo date -u -s "$GMT" >/dev/null 2>&1 || true

MYIP="$(curl -4 -s -m 10 https://ifconfig.me)"
SSH="ssh -i $KEY_PATH -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 ubuntu@"

discover() {
  local state
  state="$(aws ec2 describe-instances --instance-ids "$INSTANCE" --region "$REGION" \
    --query 'Reservations[].Instances[0].State.Name' --output text 2>/dev/null || true)"
  IP="$(aws ec2 describe-instances --instance-ids "$INSTANCE" --region "$REGION" \
    --query 'Reservations[].Instances[0].PublicIpAddress' --output text 2>/dev/null || true)"
  PRIVATE="$(aws ec2 describe-instances --instance-ids "$INSTANCE" --region "$REGION" \
    --query 'Reservations[].Instances[0].PrivateIpAddress' --output text 2>/dev/null || true)"
  [[ "$state" == "running" && "$IP" != "None" && -n "$IP" ]] || \
    die "instance $INSTANCE is $state with no public IP; run --prepare"
  HOST="${HOST:-${IP//./-}.nip.io}"
  SSH="ssh -i $KEY_PATH -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 ubuntu@$IP"
}

prepare() {
  log "prepare: instance"
  local state
  state="$(aws ec2 describe-instances --instance-ids "$INSTANCE" --region "$REGION" \
    --query 'Reservations[].Instances[0].State.Name' --output text)"
  if [[ "$state" != "running" ]]; then
    aws ec2 start-instances --instance-ids "$INSTANCE" --region "$REGION" >/dev/null
    aws ec2 wait instance-running --instance-ids "$INSTANCE" --region "$REGION"
  fi
  discover

  for port in 22 6443; do
    aws ec2 authorize-security-group-ingress --group-id "$SG" --region "$REGION" \
      --protocol tcp --port "$port" --cidr "$MYIP/32" >/dev/null 2>&1 || true
  done
  for i in $(seq 1 20); do
    timeout 5 bash -c "</dev/tcp/$IP/22" 2>/dev/null && break
    sleep 3
  done

  log "prepare: k3s API certificate SAN"
  cat > "$WORK/add-san.py" <<'PY'
import os
p = "/etc/systemd/system/k3s.service"
ip = os.environ["NEW_IP"]
lines = open(p).read().splitlines()
if ip not in "\n".join(lines):
    for i, line in enumerate(lines):
        if line.strip() == "server " + chr(92):
            lines.insert(i + 1, "'--tls-san' " + chr(92))
            lines.insert(i + 2, "'" + ip + "' " + chr(92))
            break
    open(p, "w").write("\n".join(lines) + "\n")
PY
  local b64
  b64="$(base64 -w0 "$WORK/add-san.py")"
  $SSH "echo $b64 | base64 -d | sudo env NEW_IP=$IP python3 - && \
        sudo systemctl daemon-reload && sudo systemctl restart k3s" >/dev/null 2>&1 || true

  $SSH 'sudo cat /etc/rancher/k3s/k3s.yaml' > "$KUBECONFIG"
  sed -i "s#https://127.0.0.1:6443#https://$IP:6443#" "$KUBECONFIG"
  chmod 600 "$KUBECONFIG"
  export KUBECONFIG
  for i in $(seq 1 30); do
    kubectl get nodes --no-headers >/dev/null 2>&1 && break
    sleep 5
  done
  kubectl get nodes --no-headers | head -1

  log "prepare: ingress hosts and certificates"
  sed "s/GRAFANA_HOST_PLACEHOLDER/grafana-$HOST/g" deploy/production/grafana-ingress.yaml | kubectl apply -f - >/dev/null
  sed "s/DEMO_HOST_PLACEHOLDER/demo-$HOST/g" deploy/production/demo-ingress.yaml | kubectl apply -f - >/dev/null
  helm upgrade changemedic deploy/charts/changemedic -n changemedic \
    -f deploy/production/values.yaml \
    --set ingress.host="$HOST" --set externalUrl="https://$HOST" \
    --wait=false >/dev/null
  for pair in "changemedic changemedic-tls" "monitoring changemedic-grafana-tls" "demo changemedic-demo-tls"; do
    set -- $pair; ns=$1; cert=$2
    for i in $(seq 1 60); do
      ready="$(kubectl -n "$ns" get certificate "$cert" \
        -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
      [[ "$ready" == "True" ]] && { note "$cert ready"; break; }
      sleep 5
    done
    [[ "$ready" == "True" ]] || die "certificate $cert did not become Ready"
  done
  curl -fsS "https://$HOST/healthz" >/dev/null || die "console health check failed"
  curl -fsS "https://demo-$HOST/" >/dev/null || die "demo app check failed"
  note "console https://$HOST"
  note "demo app https://demo-$HOST/"
}

fault() {
  discover
  export KUBECONFIG
  BASE="https://$HOST"
  export BASE
  export CM_URL="$BASE"
  ADMIN_PASSWORD="$(kubectl -n changemedic get secret changemedic-auth \
    -o jsonpath='{.data.admin-password}' | base64 -d)"

  log "fault: login"
  local body login csrf
  body="$(python3 -c 'import json,sys;print(json.dumps({"email":"admin@changemedic.local","password":sys.argv[1]}))' "$ADMIN_PASSWORD")"
  login="$(curl -s -c "$JAR" -X POST "$BASE/auth/login" -H 'content-type: application/json' --data-binary "$body")"
  csrf="$(python3 -c 'import json,sys;print(json.load(sys.stdin)["csrf_token"])' <<< "$login")"
  note "admin session ok"

  log "fault: ensure the buggy image is on the node"
  if ! $SSH 'sudo k3s ctr images list | grep -q changemedic-payments-api:1.1.0'; then
    git bundle create "$WORK/cm.bundle" HEAD >/dev/null
    scp -q -i "$KEY_PATH" "$WORK/cm.bundle" "ubuntu@$IP:/tmp/cm.bundle"
    $SSH 'cd ~/changemedic && git fetch -q /tmp/cm.bundle && git reset --hard -q FETCH_HEAD && \
      sudo docker build -q --build-arg VARIANT=v1.1.0 --build-arg APP_VERSION=1.1.0 \
        -t ghcr.io/its-sujeet/changemedic-payments-api:1.1.0 services/demo-payments-api >/dev/null && \
      sudo docker save ghcr.io/its-sujeet/changemedic-payments-api:1.1.0 | sudo k3s ctr images import - >/dev/null'
  fi
  note "buggy image ready"

  log "fault: record healthy ledger row"
  ./scripts/report-deploy.sh --release checkout-api --namespace demo --deployed-by ci-deploy.sh >/dev/null
  note "report-deploy ok"

  log "fault: deploy S5"
  ./scripts/ci-deploy.sh --release checkout-api --namespace demo \
    --set nameOverride=checkout-api \
    -f deploy/scenarios/_downtime.yaml \
    -f deploy/scenarios/s5-code-regression.yaml > "$WORK/deploy.log"
  kubectl -n demo get deploy checkout-api -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'

  log "fault: generate traffic"
  (nohup env KUBECONFIG="$KUBECONFIG" kubectl -n demo port-forward svc/checkout-api 8086:80 \
    > "$WORK/portforward.log" 2>&1 & echo $! > "$WORK/pf.pid")
  PF_PIDS="$(cat "$WORK/pf.pid") $PF_PIDS"
  sleep 4
  for i in $(seq 1 120); do
    curl -s -o /dev/null -X POST http://127.0.0.1:8086/charge \
      -H 'content-type: application/json' -d '{"amount":5000}'
  done
  curl -s -o /dev/null -w 'sample status: %{http_code}\n' -X POST \
    http://127.0.0.1:8086/charge -H 'content-type: application/json' -d '{"amount":5000}'

  log "fault: wait for a new incident"
  local before after id
  before="$(curl -s -b "$JAR" "$BASE/incidents?limit=20" | \
    python3 -c 'import json,sys;d=json.load(sys.stdin);print(d[0]["id"] if d else "")')"
  for i in $(seq 1 12); do
    after="$(curl -s -b "$JAR" "$BASE/incidents?limit=20" | \
      python3 -c 'import json,sys;d=json.load(sys.stdin);print(d[0]["id"] if d else "")')"
    [[ -n "$after" && "$after" != "$before" ]] && break
    sleep 10
  done
  id="$after"
  [[ -n "$id" && "$id" != "$before" ]] || die "no new incident appeared"
  note "incident $id"

  log "fault: classify"
  for i in $(seq 1 12); do
    curl -s -b "$JAR" "$BASE/incidents/$id" -o "$WORK/incident.json"
    local fault_class
    fault_class="$(WORK="$WORK" python3 -c 'import json,os;print(json.load(open(os.environ["WORK"]+"/incident.json")).get("fault_class") or "")')"
    [[ -n "$fault_class" ]] && break
    curl -s -b "$JAR" -X POST "$BASE/incidents/$id/investigate" \
      -H "X-CSRF-Token: $csrf" -o /dev/null || true
    sleep 10
  done
  WORK="$WORK" python3 - <<'PY'
import json, os
d = json.load(open(os.environ["WORK"] + "/incident.json"))
print("fault", d.get("fault_class"), "confidence", d.get("confidence"))
for s in d.get("stages") or []:
    print(" ", s.get("name"), s.get("status"), (s.get("detail") or s.get("message") or "")[:110])
PY

  log "fault: reproduce"
  curl -s -b "$JAR" -X POST "$BASE/incidents/$id/reproduce" \
    -H "X-CSRF-Token: $csrf" -o /dev/null -w 'HTTP %{http_code}\n'
  local status=""
  for i in $(seq 1 24); do
    curl -s -b "$JAR" "$BASE/incidents/$id" -o "$WORK/incident.json"
    status="$(WORK="$WORK" python3 -c 'import json,os;print(json.load(open(os.environ["WORK"]+"/incident.json"))["status"])')"
    [[ "$status" == "reproduced" || "$status" == "awaiting_approval" ]] && break
    sleep 5
  done
  note "status $status"

  log "fault: approve and verify"
  curl -s -b "$JAR" -X POST "$BASE/incidents/$id/apply" \
    -H "X-CSRF-Token: $csrf" -o /dev/null -w 'HTTP %{http_code}\n'
  for i in $(seq 1 30); do
    curl -s -b "$JAR" "$BASE/incidents/$id" -o "$WORK/incident.json"
    status="$(WORK="$WORK" python3 -c 'import json,os;print(json.load(open(os.environ["WORK"]+"/incident.json"))["status"])')"
    [[ "$status" == "resolved" || "$status" == "verification_failed" ]] && break
    sleep 10
  done
  WORK="$WORK" python3 - <<'PY'
import json, os
d = json.load(open(os.environ["WORK"] + "/incident.json"))
print("FINAL", d["status"], "verified", d.get("verified"))
for s in d.get("stages") or []:
    print(" ", s.get("name"), s.get("status"), (s.get("detail") or s.get("message") or "")[:190])
PY
}

client_portal() {
  discover
  BASE="https://$HOST"
  local admin_body login csrf project invite token signup
  ADMIN_PASSWORD="$(kubectl -n changemedic get secret changemedic-auth \
    -o jsonpath='{.data.admin-password}' | base64 -d)"
  admin_body="$(python3 -c 'import json,sys;print(json.dumps({"email":"admin@changemedic.local","password":sys.argv[1]}))' "$ADMIN_PASSWORD")"
  login="$(curl -s -c "$JAR" -X POST "$BASE/auth/login" -H 'content-type: application/json' --data-binary "$admin_body")"
  csrf="$(python3 -c 'import json,sys;print(json.load(sys.stdin)["csrf_token"])' <<< "$login")"
  project="$(curl -s -b "$JAR" "$BASE/projects" | \
    python3 -c 'import json,sys;d=json.load(sys.stdin);print(next((p["id"] for p in d if p["id"]=="checkout-api-demo" or p.get("service")=="checkout-api"), d[0]["id"] if d else ""))')"
  [[ -n "$project" ]] || die "no project exists; run --prepare or --fault first"
  invite="$(curl -s -b "$JAR" -X POST "$BASE/auth/invites" \
    -H 'content-type: application/json' -H "X-CSRF-Token: $csrf" \
    --data-binary "$(python3 -c 'import json,sys;print(json.dumps({"email":"showcase-client@example.com","role":"client","project_ids":[sys.argv[1]]}))' "$project")")"
  token="$(python3 -c 'import json,sys;print(json.load(sys.stdin).get("token",""))' <<< "$invite")"
  if [[ -n "$token" ]]; then
    signup="$(curl -s -X POST "$BASE/auth/signup" -H 'content-type: application/json' \
      --data-binary "$(python3 -c 'import json,sys;print(json.dumps({"token":sys.argv[1],"email":"showcase-client@example.com","password":"showcase-123"}))' "$token")")" || true
    note "client account created for $project"
  else
    note "client account may already exist"
  fi
  log "developer portal"
  note "URL:      $BASE/client"
  note "email:    showcase-client@example.com"
  note "password: showcase-123"
  note "project:  $project (the scope-check button must show HTTP 403)"
  note "demo app: https://demo-$HOST/ (generate live traffic here)"
}

cleanup() {
  for pid in $PF_PIDS; do kill "$pid" 2>/dev/null || true; done
  pids="$(ss -ltnp 2>/dev/null | grep -E ':(8086|8083|9090|3000) ' | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | sort -u)"
  for pid in $pids; do kill "$pid" 2>/dev/null || true; done
  aws ec2 stop-instances --instance-ids "$INSTANCE" --region "$REGION" 2>/dev/null || true
  note "instance stopped, port-forwards killed"
}

trap 'for pid in $PF_PIDS; do kill "$pid" 2>/dev/null || true; done' EXIT

[[ "$DO_PREPARE" -eq 1 ]] && prepare
[[ "$DO_FAULT" -eq 1 ]] && fault
[[ "$DO_CLIENT" -eq 1 ]] && client_portal
[[ "$DO_CLEANUP" -eq 1 ]] && cleanup

log "done"
note "console: https://${HOST:-<see prepare>}"
note "logs: $WORK"
