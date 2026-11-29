# Live showcase plan — show every feature in real time

This is the runbook for a **live, teacher-facing demonstration**. It assumes the
EC2 instance is currently **stopped** (`i-0e44fbb32a2c4d8da`) and that the goal
is to show both the accumulated evidence and a new failure chain created in
front of the audience.

Total time: **25 minutes**. If you only have 10 minutes, use
`TEACHER_GUIDE.md` instead.

## 0. Before anything else

Work from the repo root. Three things commonly break a live demo:

```bash
# 1) This workstation's clock drifts; AWS rejects signatures if it is ahead.
sudo date -u -s "$(curl -sI -m 10 https://aws.amazon.com | grep -i '^date:' | sed 's/^[Dd]ate: //' | tr -d '\r')"

# 2) Your public IP changes; SSH/API rules must allow the current one.
MYIP=$(curl -4 -s -m 10 https://ifconfig.me)

# 3) The browser session may be stale. Keep a fresh tab ready for the console.
```

Credentials are **not hardcoded** in the demo:

```bash
export KUBECONFIG=/tmp/cm-k3s.yaml
ADMIN_PASSWORD=$(kubectl -n changemedic get secret changemedic-auth \
  -o jsonpath='{.data.admin-password}' | base64 -d)
echo "$ADMIN_PASSWORD"
```

## 1. Bring the instance up (Option A — recommended)

The instance has all previous incidents, capsules and ledger rows. Reusing it
lets you show history **and** create a new incident live.

```bash
INSTANCE=i-0e44fbb32a2c4d8da
aws ec2 start-instances --instance-ids $INSTANCE --region ap-south-1 >/dev/null
aws ec2 wait instance-running --instance-ids $INSTANCE --region ap-south-1
IP=$(aws ec2 describe-instances --instance-ids $INSTANCE \
  --query 'Reservations[].Instances[0].PublicIpAddress' --output text)
PRIVATE=$(aws ec2 describe-instances --instance-ids $INSTANCE \
  --query 'Reservations[].Instances[0].PrivateIpAddress' --output text)
HOST="${IP//./-}.nip.io"
echo "$IP $PRIVATE $HOST"
```

Because the Elastic IP was released, the public address is new. Fix SSH/API
access, the k3s certificate SAN and both hostnames:

```bash
for p in 22 6443; do
  aws ec2 authorize-security-group-ingress --group-id sg-0df10276733972aae \
    --protocol tcp --port $p --cidr $MYIP/32 >/dev/null 2>&1 || true
done

cat > /tmp/cm-san.py <<'PY'
import os

p = "/etc/systemd/system/k3s.service"
ip = os.environ["NEW_IP"]
lines = open(p).read().splitlines()
for i, line in enumerate(lines):
    if line.strip() == "server " + '\\':
        lines.insert(i + 1, "'--tls-san'")
        lines.insert(i + 2, "'" + ip + "' " + '\\')
        break
open(p, "w").write("\n".join(lines) + "\n")
PY
B64=$(base64 -w0 /tmp/cm-san.py)
ssh -i ~/.ssh/changemedic-k3s.pem ubuntu@$IP \
  "echo $B64 | base64 -d | sudo env NEW_IP=$IP python3 - && \
   sudo systemctl daemon-reload && sudo systemctl restart k3s"

ssh -i ~/.ssh/changemedic-k3s.pem ubuntu@$IP 'sudo cat /etc/rancher/k3s/k3s.yaml' > /tmp/cm-k3s.yaml
sed -i "s#https://127.0.0.1:6443#https://$IP:6443#" /tmp/cm-k3s.yaml
chmod 600 /tmp/cm-k3s.yaml
export KUBECONFIG=/tmp/cm-k3s.yaml
kubectl get nodes --no-headers
```

Update the ingress hosts and wait for fresh certificates:

```bash
sed "s/GRAFANA_HOST_PLACEHOLDER/grafana-$HOST/g" deploy/production/grafana-ingress.yaml | kubectl apply -f -

helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  -f deploy/production/values.yaml \
  --set ingress.host=$HOST --set externalUrl=https://$HOST \
  --wait=false >/dev/null

for pair in "changemedic changemedic-tls" "monitoring changemedic-grafana-tls"; do
  set -- $pair; ns=$1; cert=$2
  for i in $(seq 1 60); do
    r=$(kubectl -n $ns get certificate $cert \
      -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)
    [ "$r" = "True" ] && break
    sleep 5
  done
done

curl -fsS https://$HOST/healthz && echo
curl -fsS https://grafana-$HOST/api/health -u admin:changemedic-grafana >/dev/null && echo grafana-ok
```

## 1b. Alternative — fresh instance (Option B)

Use this if you want an empty ledger and a clean story:

```bash
./scripts/redeploy-fast.sh --create
```

The script prints the new URL and the generated admin password. It also
installs the AI bridge on the node and wires the Secret.

## 2. Prepare the demo state (2 minutes)

On the existing instance, record a healthy release for `checkout-api` so the
correlator has a last-good row to diff against. This is the single most
important preparation step — earlier demos produced "0 fields changed" when
this was skipped.

```bash
export KUBECONFIG=/tmp/cm-k3s.yaml CM_URL=https://$HOST
./scripts/report-deploy.sh --release checkout-api --namespace demo --deployed-by ci-deploy.sh
```

Create a client account for the scoping proof:

```bash
BASE=https://$HOST
LOGIN=$(curl -s -c /tmp/showcase-admin.jar -X POST $BASE/auth/login \
  -H 'content-type: application/json' \
  -d "{\"email\":\"admin@changemedic.local\",\"password\":\"$ADMIN_PASSWORD\"}")
CSRF=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["csrf_token"])' <<< "$LOGIN")
INV=$(curl -s -b /tmp/showcase-admin.jar -X POST $BASE/auth/invites \
  -H 'content-type: application/json' -H "X-CSRF-Token: $CSRF" \
  -d '{"email":"showcase-client@example.com","role":"client","project_ids":["checkout-api-demo"]}')
TOKEN=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["token"])' <<< "$INV")
curl -s -c /tmp/showcase-client.jar -X POST $BASE/auth/signup \
  -H 'content-type: application/json' \
  -d "{\"token\":\"$TOKEN\",\"email\":\"showcase-client@example.com\",\"password\":\"showcase-123\"}"
```

For the fault-injection part only, `LIVE_FAULT_DEMO.md` has an expanded,
command-by-command script with speaker lines and a failure-recovery table.

## 3. Show plan — 25 minutes

| Time | Screen | Action | Expected observation | Point to make |
|---|---|---|---|---|
| 0:00 | Terminal | Show `kubectl get nodes`, `https://$HOST/healthz` | node Ready, 200 with valid cert | "Real EC2, real k3s, real TLS." |
| 1:00 | Console | Sign in as admin; press `d` | project panels + control plane + baselines + Protect + Active alerts | "One static file; two audiences, scoped server-side." |
| 2:30 | Console | Click the bell | count badge; alerts and notifications drawer | "Alerts from Prometheus, notifications derived from incidents." |
| 3:30 | Console | Switch to client account / use `/tmp/showcase-client.jar` in curl | own dashboard 200, control plane 403, other project 404 | "A URL cannot widen scope." |
| 4:30 | Grafana | Open `https://grafana-$HOST` | 2 dashboards, panels with data | "Same PromQL; editable variables make it an operator tool." |
| 5:30 | Terminal | Start monitoring gate: port-forwards + `verify-monitoring.sh` | `monitoring verified` | "Targets, rules, series, panels and scoping are a script." |
| 7:00 | Terminal | `./scripts/ci-deploy.sh --release checkout-api --namespace demo --set nameOverride=checkout-api` | healthy ledger row | "Every deploy goes through one path, good or bad." |
| 7:45 | Terminal | `./scripts/ci-deploy.sh ... -f deploy/scenarios/s5-code-regression.yaml` | image `1.1.0`, new ledger row | "A real image change, not a flag." |
| 8:30 | Terminal | Generate traffic (below) | 500s on `/charge` | "Pods are Ready; only traffic exposes the bug." |
| 9:00 | Console | Watch new incident appear | `logwatch` or `alertmanager` incident within ~30–120 s | "Three detectors, one incident path." |
| 10:00 | Console | Open incident → stages | collect/correlate/hypothesize/capsule done | "4 fields changed → code_regression 0.78." |
| 11:00 | Console | Evidence → Capsule → AI card | sealed JSON, advisory review | "Evidence is hashed; AI explains but decides nothing." |
| 12:00 | Console | Reproduce | `code_regression reproduced in cm-repro-...` | "Real isolated replay with deny-all policy." |
| 13:00 | Console | Approve & apply | helm rollback, stage 8 running | "Policy requires a human in assist mode." |
| 14:30 | Console | Wait for stage 8 | `0% error rate over 60s; N/N checks passed`, `resolved/verified=true` | "The fix is proven, not assumed." |
| 16:00 | Browser | Show `docs/presentation/ChangeMedic-Presentation.pdf` slide 10 | result table | "This is recorded and repeatable." |
| 17:00 | Terminal | `pytest` summary + CI run | 275 passed, 9 jobs | "Quality gate, not a claim." |
| 18:00 | Docs | Show `docs/status.md` P0–P18 | IDs and outputs | "Everything is indexed." |
| 19:00 | Discussion | State limits | Shirudo gated, one node, nip.io, free-tier AI | "Precise about what is not done." |
| 20:00–25:00 | Q&A | Jump to speaker notes / docs | — | — |

## Traffic generation for the live failure

```bash
(nohup env KUBECONFIG=/tmp/cm-k3s.yaml kubectl -n demo port-forward svc/checkout-api 8086:80 \
  >/tmp/showcase-pf.log 2>&1 &)
sleep 4
for i in $(seq 1 120); do
  curl -s -o /dev/null -X POST http://127.0.0.1:8086/charge \
    -H 'content-type: application/json' -d '{"amount":5000}'
done
curl -s -o /dev/null -w 'sample status: %{http_code}\n' -X POST \
  http://127.0.0.1:8086/charge -H 'content-type: application/json' -d '{"amount":5000}'
```

Expected: `sample status: 500` and the log watcher opens an incident within one
30-second tick.

## Monitoring gate command block

```bash
for spec in \
  'monitoring svc/monitoring-kube-prometheus-prometheus 9090:9090' \
  'monitoring svc/monitoring-grafana 3000:80' \
  'changemedic svc/changemedic 8083:80'; do
  set -- $spec
  (nohup env KUBECONFIG=/tmp/cm-k3s.yaml kubectl -n "$1" port-forward "$2" "$3" \
    >/tmp/showcase-$1-$3.log 2>&1 &)
done
sleep 5
CM_PROM_URL=http://127.0.0.1:9090 \
CM_API_URL=http://127.0.0.1:8083 \
CM_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
./scripts/verify-monitoring.sh
```

## If something fails during the live demo

| Failure | Recovery |
|---|---|
| AWS signature error | Re-run the clock fix in section 0. |
| SSH timeout | Re-run the SG rule for the current `$MYIP`. |
| TLS verify fails | k3s SAN was not updated; redo the SAN step and `kubectl get nodes`. |
| Cert not Ready | Check `kubectl -n changemedic describe certificate changemedic-tls`; CA rate limits can delay issuance. |
| No incident appears | Generate more traffic; check `curl -s http://127.0.0.1:9090/api/v1/alerts`. |
| Correlator says "0 fields changed" | Re-run the healthy `report-deploy.sh` step, then re-investigate. |
| AI review 502 | Free-tier limit; say so and show a previously stored review in `docs/status.md`. |
| Verification fails on the log check | Wait for stage 8 to finish; the 30 s Loki window needs post-rollback time. |

Keep the screenshots in `docs/presentation/screenshots/` and the saved IDs in
`docs/status.md` as fallbacks — never improvise numbers on stage.

## End the showcase

```bash
aws ec2 stop-instances --instance-ids i-0e44fbb32a2c4d8da --region ap-south-1
for p in 8083 9090 3000 8086; do
  pid=$(ss -ltnp 2>/dev/null | grep ":$p " | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -1)
  [ -n "$pid" ] && kill "$pid" 2>/dev/null
done
```
