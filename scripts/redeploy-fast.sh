#!/usr/bin/env bash
# One command to go from a fresh EC2 instance to a fully deployed ChangeMedic.
# Idempotent: safe to re-run after a stop/start or on a replacement instance.
#
#   export CM_KUBECONFIG=~/.kube/changemedic-prod
#   ./scripts/redeploy-fast.sh --instance i-0df53b6329b83db77 --key ~/.ssh/changemedic-k3s.pem
#
# For a brand-new instance instead of a stopped one, add --create.
# The workstation needs aws, ssh/scp, kubectl, helm, docker, git, curl, jq.
set -euo pipefail
cd "$(dirname "$0")/.."

REGION="${CM_REGION:-ap-south-1}"
AMI="${CM_AMI:-ami-09d8c1e69d114dbf7}"          # Ubuntu 24.04 in ap-south-1
INSTANCE_TYPE="${CM_INSTANCE_TYPE:-t3.large}"
KEY_PATH="${CM_KEY_PATH:-$HOME/.ssh/changemedic-k3s.pem}"
KEY_NAME="${CM_KEY_NAME:-changemedic-k3s}"
SG="${CM_SG:-sg-0df10276733972aae}"
SUBNET="${CM_SUBNET:-subnet-0c9adebc4ac070579}"
ROOT="$(pwd)"
CREATE=0
INSTANCE="${CM_INSTANCE:-i-0df53b6329b83db77}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --instance) INSTANCE="$2"; shift 2 ;;
    --key)      KEY_PATH="$2"; shift 2 ;;
    --create)   CREATE=1; shift ;;
    --region)   REGION="$2"; shift 2 ;;
    -h|--help)  sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

# The host clock drifting ahead of real time makes the AWS SDK reject every
# signature with "Signature not yet current". Fix it first, quietly.
GMT="$(curl -sI -m 10 https://aws.amazon.com | grep -i '^date:' | sed 's/^[Dd]ate: //' | tr -d '\r')"
[[ -n "$GMT" ]] && sudo date -u -s "$GMT" >/dev/null 2>&1 || true

echo "==> instance"
if [[ "$CREATE" -eq 1 ]]; then
  INSTANCE="$(aws ec2 run-instances --region "$REGION" --image-id "$AMI" \
    --instance-type "$INSTANCE_TYPE" --key-name "$KEY_NAME" \
    --security-group-ids "$SG" --subnet-id "$SUBNET" --associate-public-ip-address \
    --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=40,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}' \
    --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=changemedic-prod},{Key=project,Value=changemedic}]' \
    --count 1 --query 'Instances[0].InstanceId' --output text)"
  echo "created $INSTANCE"
fi
STATE="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$INSTANCE" \
  --query 'Reservations[].Instances[0].State.Name' --output text)"
if [[ "$STATE" != "running" ]]; then
  aws ec2 start-instances --region "$REGION" --instance-ids "$INSTANCE" >/dev/null
fi
aws ec2 wait instance-running --region "$REGION" --instance-ids "$INSTANCE"
IP="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$INSTANCE" \
  --query 'Reservations[].Instances[0].PublicIpAddress' --output text)"
NODE_IP="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$INSTANCE" \
  --query 'Reservations[].Instances[0].PrivateIpAddress' --output text)"
MYIP="$(curl -4 -s -m 10 https://ifconfig.me)"
for port in 22 6443; do
  aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SG" \
    --protocol tcp --port "$port" --cidr "$MYIP/32" >/dev/null 2>&1 || true
done
echo "public=$IP private=$NODE_IP"

SSH="ssh -i $KEY_PATH -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 ubuntu@$IP"
for i in $(seq 1 30); do timeout 5 bash -c "</dev/tcp/$IP/22" 2>/dev/null && break; sleep 3; done

echo "==> node prerequisites + k3s"
$SSH 'sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io git jq >/dev/null'
if ! $SSH 'systemctl is-active --quiet k3s'; then
  $SSH 'curl -sfL https://get.k3s.io | sudo INSTALL_K3S_EXEC="--write-kubeconfig-mode 644" sh - >/tmp/k3s-install.log 2>&1'
fi
# Add the current public IP to the API server certificate SAN. Send the small
# Python edit as base64 so nested shell quoting cannot corrupt the systemd unit.
cat > /tmp/cm-add-san.py <<PYEOF
p = "/etc/systemd/system/k3s.service"
s = open(p).read()
ip = "$IP"
if ip not in s:
    needle = "    server \\\n"
    if needle in s:
        s = s.replace(needle, needle + "\t'--tls-san' \\\n\t'" + ip + "' \\\n", 1)
    else:
        s = s.replace("ExecStart=/usr/local/bin/k3s \\\n",
                      "ExecStart=/usr/local/bin/k3s \\\n    '--tls-san' '" + ip + "' \\\n", 1)
    open(p, "w").write(s)
    print("added SAN", ip)
PYEOF
SAN_B64="$(base64 -w0 /tmp/cm-add-san.py)"
$SSH "echo $SAN_B64 | base64 -d | sudo python3 -" || true
$SSH 'sudo systemctl daemon-reload && sudo systemctl restart k3s' || true

$SSH 'sudo cat /etc/rancher/k3s/k3s.yaml' > /tmp/cm-k3s.yaml
sed -i "s#https://127.0.0.1:6443#https://$IP:6443#" /tmp/cm-k3s.yaml
chmod 600 /tmp/cm-k3s.yaml
export KUBECONFIG=/tmp/cm-k3s.yaml
for i in $(seq 1 30); do kubectl get nodes --no-headers >/dev/null 2>&1 && break; sleep 5; done
kubectl get nodes --no-headers

echo "==> source + images"
git bundle create /tmp/cm-deploy.bundle HEAD >/dev/null
scp -q -i "$KEY_PATH" /tmp/cm-deploy.bundle "ubuntu@$IP:/tmp/cm-deploy.bundle"
$SSH 'cd ~/changemedic 2>/dev/null || git clone -q /tmp/cm-deploy.bundle ~/changemedic; cd ~/changemedic && git fetch -q /tmp/cm-deploy.bundle && git reset --hard -q FETCH_HEAD'
$SSH 'set -e; cd ~/changemedic
  for spec in "api:services/changemedic-api:ghcr.io/its-sujeet/changemedic-api:0.1.0" \
              "app:services/demo-payments-api:ghcr.io/its-sujeet/changemedic-payments-api:1.0.0"; do
    name="${spec%%:*}"; rest="${spec#*:}"; ctx="${rest%%:*}"; ref="${rest#*:}"
    sudo docker build -q -t "$ref" "$ctx" >/dev/null
    sudo docker save "$ref" | sudo k3s ctr images import - >/dev/null
    echo "image $name loaded"
  done
  # The S5 demo needs the genuinely buggy prior build on the node. Building it
  # here means the live fault can be triggered immediately after deployment.
  sudo docker build -q --build-arg VARIANT=v1.1.0 --build-arg APP_VERSION=1.1.0 \
    -t ghcr.io/its-sujeet/changemedic-payments-api:1.1.0 services/demo-payments-api >/dev/null
  sudo docker save ghcr.io/its-sujeet/changemedic-payments-api:1.1.0 | sudo k3s ctr images import - >/dev/null
  echo "image buggy loaded"' || { echo "image build failed" >&2; exit 1; }

echo "==> namespaces, demo workload, Postgres"
kubectl create namespace demo --dry-run=client -o yaml | kubectl apply -f - >/dev/null
helm upgrade --install payments-api deploy/charts/payments-api -n demo \
  --set nameOverride=payments-api --set image.repository=ghcr.io/its-sujeet/changemedic-payments-api \
  --set image.tag=1.0.0 --set image.pullPolicy=Never --wait --timeout 4m >/dev/null
# The demo-workloads PodMonitor selects pods named checkout-api; without this
# second release the monitoring gate reports that target as unknown.
helm upgrade --install checkout-api deploy/charts/payments-api -n demo \
  --set nameOverride=checkout-api --set image.repository=ghcr.io/its-sujeet/changemedic-payments-api \
  --set image.tag=1.0.0 --set image.pullPolicy=Never --wait --timeout 4m >/dev/null
# Expose the demo application frontend served by checkout-api at `/`.
sed "s/DEMO_HOST_PLACEHOLDER/demo-$HOST/g" deploy/production/demo-ingress.yaml | kubectl apply -f - >/dev/null

echo "==> observability stack"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo add grafana https://grafana.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update >/dev/null 2>&1
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack -n monitoring \
  --create-namespace -f deploy/monitoring/stack-values.yaml --wait --timeout 15m >/dev/null
kubectl apply -n monitoring -f deploy/monitoring/prometheus-rules.yaml >/dev/null
kubectl apply -f deploy/monitoring/demo-podmonitor.yaml >/dev/null
kubectl create configmap changemedic-dashboards -n monitoring \
  --from-file=changemedic-demo.json=deploy/monitoring/grafana-dashboard.json \
  --from-file=changemedic-admin.json=deploy/monitoring/changemedic-admin.json \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label configmap changemedic-dashboards -n monitoring grafana_dashboard=1 --overwrite >/dev/null
helm upgrade --install loki grafana/loki -n observability --create-namespace \
  -f deploy/observability/loki-values.yaml --wait --timeout 10m >/dev/null
helm upgrade --install alloy grafana/alloy -n observability \
  -f deploy/observability/alloy-values.yaml --wait --timeout 8m >/dev/null

echo "==> AI bridge on the node"
$SSH 'cd ~/changemedic && sudo bash deploy/ai/install-bridge.sh' > /tmp/bridge-install.log 2>&1 || { tail -20 /tmp/bridge-install.log; exit 1; }
LOCAL_KEY="$(grep 'local key' /tmp/bridge-install.log | sed 's/.*: //')"
[[ -n "$LOCAL_KEY" ]] || { echo "could not read bridge key" >&2; tail -20 /tmp/bridge-install.log; exit 1; }
kubectl -n changemedic create namespace changemedic --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n changemedic create secret generic ai-key --from-literal=key="$LOCAL_KEY" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null

echo "==> ChangeMedic + TLS"
HOST="${IP//./-}.nip.io"
./deploy/production/install.sh --host "$HOST" >/tmp/cm-install.log 2>&1 || { tail -30 /tmp/cm-install.log; exit 1; }
# install.sh generates the auth/DB Secrets and the Postgres StatefulSet, installs
# cert-manager and the issuer, applies both ingresses, then helm install.
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  -f deploy/production/values.yaml \
  --set ingress.host="$HOST" --set externalUrl="https://$HOST" \
  --set ai.enabled=true --set ai.url="http://$NODE_IP:10181/v1" \
  --set ai.existingSecret=ai-key --set ai.model=hy4-flash-free \
  --set ai.fallbackModels=beam-free,big-pickle --set ai.maxInputChars=6000 \
  --wait=false >/dev/null 2>&1
kubectl -n changemedic rollout status deploy/changemedic --timeout=300s
for cert in changemedic-tls changemedic-grafana-tls changemedic-demo-tls; do
  for i in $(seq 1 60); do
    ns=changemedic
    [[ "$cert" == *grafana* ]] && ns=monitoring
    [[ "$cert" == *demo* ]] && ns=demo
    ready="$(kubectl -n "$ns" get certificate "$cert" \
      -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
    [[ "$ready" == "True" ]] && break
    sleep 5
  done
done

echo "==> smoke test"
curl -fsS "https://$HOST/healthz" >/dev/null
curl -fsS "https://grafana-$HOST/api/health" -u admin:changemedic-grafana >/dev/null
curl -fsS "https://demo-$HOST/" >/dev/null
kubectl -n observability get pods --no-headers | grep -vE 'Running|Completed' && exit 1 || true
echo
ADMIN_PASSWORD="$(grep 'admin password:' /tmp/cm-install.log | sed 's/.*admin password: *//')"
echo "    ChangeMedic: https://$HOST"
echo "    login:       admin@changemedic.local / ${ADMIN_PASSWORD:-<see /tmp/cm-install.log>}"
echo "    Grafana:     https://grafana-$HOST (admin / changemedic-grafana)"
echo "    Demo app:    https://demo-$HOST/"
echo "    instance:    $INSTANCE ($IP)"
