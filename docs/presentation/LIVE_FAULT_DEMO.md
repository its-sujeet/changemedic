You can run the whole fault demo as a script: `./scripts/demo-showcase.sh --all`
(prepare + fault), `--prepare`, `--fault`, or `--cleanup`.

# Triggering a live fault — exact show script

This is the part of the showcase where the audience watches a failure happen.
Use **S5 (code regression)** because the pods stay Ready — only replayed traffic
exposes the bug. That makes the point that monitoring alone cannot explain it.

Prerequisite: the instance is up and TLS was reissued as described in
`LIVE_DEMO_PLAN.md` sections 0–1. Set these once:

```bash
export KUBECONFIG=/tmp/cm-k3s.yaml
IP=$(aws ec2 describe-instances --instance-ids i-0e44fbb32a2c4d8da \
  --query 'Reservations[].Instances[0].PublicIpAddress' --output text)
HOST="${IP//./-}.nip.io"
BASE="https://$HOST"
CM_URL="$BASE"
ADMIN_PASSWORD=$(kubectl -n changemedic get secret changemedic-auth \
  -o jsonpath='{.data.admin-password}' | base64 -d)
LOGIN=$(curl -s -c /tmp/fault-admin.jar -X POST $BASE/auth/login \
  -H 'content-type: application/json' \
  -d "{\"email\":\"admin@changemedic.local\",\"password\":\"$ADMIN_PASSWORD\"}")
CSRF=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["csrf_token"])' <<< "$LOGIN")
```

`redeploy-fast.sh` pre-builds both `1.0.0` and the buggy `1.1.0` image on the
node. If you reused an older instance, make sure `1.1.0` exists:

```bash
ssh -i ~/.ssh/changemedic-k3s.pem ubuntu@$IP \
  'sudo k3s ctr images list | grep changemedic-payments-api:1.1.0'
```

## Step 1 — record the healthy release (30 seconds)

**Say:** "Every deploy, good or bad, goes through the same reporting path. This
is the last-good row the correlator will diff against."

```bash
./scripts/report-deploy.sh --release checkout-api --namespace demo --deployed-by ci-deploy.sh
```

Expected: a ledger row with `image_tag: 1.0.0`, `status: deployed`,
`is_last_good: true`. Skip this and the correlator will say "0 fields changed".

## Step 2 — inject the real bug (30 seconds)

**Say:** "I am deploying a real prior image with a 100× fee bug, not flipping a
runtime flag. The rollout is stop-the-world so the failure is visible."

```bash
./scripts/ci-deploy.sh --release checkout-api --namespace demo \
  --set nameOverride=checkout-api \
  -f deploy/scenarios/_downtime.yaml \
  -f deploy/scenarios/s5-code-regression.yaml
```

Show on screen:

```bash
kubectl -n demo get deploy checkout-api \
  -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
# ghcr.io/its-sujeet/changemedic-payments-api:1.1.0
```

## Step 3 — generate traffic (1 minute)

Prefer generating traffic from the **demo application frontend** at
`https://demo-$HOST/`: click *Send one charge* or *Send 20 charges* and point at
the 200/500 counters. The curl loop below is the scripted fallback.



**Say:** "Pods are Ready. Nothing in `kubectl get pods` is red. We need real
traffic to expose the defect."

```bash
(nohup env KUBECONFIG=/tmp/cm-k3s.yaml kubectl -n demo port-forward svc/checkout-api 8086:80 \
  >/tmp/fault-portforward.log 2>&1 &)
sleep 4
for i in $(seq 1 120); do
  curl -s -o /dev/null -X POST http://127.0.0.1:8086/charge \
    -H 'content-type: application/json' -d '{"amount":5000}'
done
curl -s -o /dev/null -w 'sample status: %{http_code}\n' -X POST \
  http://127.0.0.1:8086/charge -H 'content-type: application/json' -d '{"amount":5000}'
```

Expected: `sample status: 500`. The log watcher opens an incident within one
30-second tick; `HighErrorRate` fires after 2 minutes.

## Step 4 — show detection (1 minute)

Refresh the console incident list. Point at:

- `trigger_source: logwatch` — "server_error burst in checkout-api logs (40 in 2m)".
- or `trigger_source: alertmanager` — "payments-api 5xx above threshold".
- `trigger_source: monitor` — "checkout-api is failing its automated health probe".

All three can fire; they are deduplicated by fingerprint and enter the same
pipeline. If the incident has no classification yet, re-run the investigation
once the ledger rows exist:

```bash
ID=$(curl -s -b /tmp/fault-admin.jar "$BASE/incidents?limit=1" | \
  python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["id"])')
curl -s -b /tmp/fault-admin.jar -X POST "$BASE/incidents/$ID/investigate" \
  -H "X-CSRF-Token: $CSRF" -o /dev/null -w 'investigate %{http_code}\n'
```

## Step 5 — show evidence (2 minutes)

Open the incident → **Evidence** and read the stage details:

```
collect:    1 pod(s), 6 event(s), 0 restart(s)
correlate:  4 field(s) changed in 2.6 min
hypothesize: top=code_regression (0.78)
capsule:    17 artefact(s), integrity ok
```

Open **Capsule** tab:

- `changeset.json` — `image.tag 1.0.0 → 1.1.0`, pull policy and rollout strategy edits.
- `logs/signatures.json` — the new error signature after the deploy.
- **AI review (advisory)** — click *Run advisory review* as admin.

**Say:** "The rule engine owns the fault class. The AI explains the same
evidence and suggests checks; it cannot change the incident or act."

## Step 6 — reproduce (1 minute)

Click **Reproduce**, or:

```bash
curl -s -b /tmp/fault-admin.jar -X POST "$BASE/incidents/$ID/reproduce" \
  -H "X-CSRF-Token: $CSRF" -o /dev/null -w 'reproduce %{http_code}\n'
```

Expected stage 6 detail:

```
code_regression reproduced in cm-repro-<incident>
```

**Say:** "This is a fresh namespace with a deny-all policy, replaying the
captured manifest — not a guess from pod state."

## Step 7 — approve the rollback and watch verification (3 minutes)

Click **Approve & apply**, or:

```bash
curl -s -b /tmp/fault-admin.jar -X POST "$BASE/incidents/$ID/apply" \
  -H "X-CSRF-Token: $CSRF" -o /dev/null -w 'apply %{http_code}\n'
```

Poll until it finishes:

```bash
for i in $(seq 1 30); do
  curl -s -b /tmp/fault-admin.jar "$BASE/incidents/$ID" -o /tmp/fault-inc.json
  python3 - <<'PY'
import json
d = json.load(open('/tmp/fault-inc.json'))
st = (d.get('stages') or [{}])[-1]
print(d['status'], st.get('name'), st.get('status'), (st.get('detail') or '')[:100])
PY
  sleep 10
done
```

Expected final stages:

```
remediate done  rollback_release via helm: helm rollback checkout-api -> revision 1
verify    done  pods Ready and 0% error rate over the last 60s
                (prometheus measurement); 4/4 regression checks passed
status: resolved, verified=true
```

**Say:** "The rollback is only called a fix after fresh traffic and the Loki log
check pass."

## If the failure does not appear

| Symptom | Fix |
|---|---|
| No `1.1.0` image | Build/import it as shown above. |
| "0 fields changed" | Re-run Step 1 healthy ledger row, then re-investigate. |
| No traffic errors | Check `kubectl -n demo logs deploy/checkout-api --tail=10`; increase request count. |
| No incident after 2 minutes | Check `curl -s http://127.0.0.1:9090/api/v1/alerts` and the log watcher query in Loki. |
| Verification fails on log check | Wait for stage 8 to complete; the 30 s Loki window must be post-rollback. |

Fallback: open the saved incident IDs in `docs/status.md` P16 and the screenshots
in `docs/presentation/screenshots/` — never invent numbers live.

## Cleanup after the show

```bash
aws ec2 stop-instances --instance-ids i-0e44fbb32a2c4d8da --region ap-south-1
for p in 8086 8083 9090 3000; do
  pid=$(ss -ltnp 2>/dev/null | grep ":$p " | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -1)
  [ -n "$pid" ] && kill "$pid" 2>/dev/null
done
```

## Developer portal proof (client side)

After the incident is created, sign in at `https://$HOST/client` with the
account created by `./scripts/demo-showcase.sh --client`. Show:

- **Managed project · wiring** — probe, policy, ledger and credential checks.
- **Incidents handled by ChangeMedic** — the live incident with status,
  fault class, verification flag and links to its report and capsule.
- **Scope check** — click the button; it must return
  `HTTP 403 admin role required`.

This is the client-side view of the same demo project the admin side manages.
