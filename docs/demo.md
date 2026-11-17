# Demo — ten minutes, one incident

Everything below is what the system prints; nothing is staged. If a command
fails, the demo is the failure — that is the point of an evidence system.

## Before the clock starts

```bash
./scripts/cluster-up.sh          # minikube profile "changemedic"
./scripts/build-images.sh        # three images, loaded into the node
./scripts/install.sh             # demo namespace + ChangeMedic (assist mode)

./scripts/dev.sh                 # port-forwards the console (:8080) and the demo (:8001)
open http://localhost:8080/
```

The console should show a healthy `payments-api` deployment and an empty or
short incident list. The `mode=assist` badge in the header is the policy mode:
`auto` actions run, `approve` actions wait for a human.

## 1. Break it (30 s)

```bash
./scripts/ci-deploy.sh -f deploy/scenarios/_downtime.yaml \
                       -f deploy/scenarios/s5-code-regression.yaml

kubectl -n demo get pods -l app.kubernetes.io/name=payments-api
# NAME                          READY   STATUS    RESTARTS   AGE
# payments-api-6d5999b5dc-7bjzf  1/1    Running   0          9s

curl -s -o /dev/null -w '%{http_code}\n' -X POST localhost:8001/charge \
  -H 'content-type: application/json' -d '{"amount":5000,"currency":"USD"}'
# 500
```

Say this out loud: **the pods are Ready, there are no restarts, no warning
events, and the service has endpoints.** Every dashboard says green. The only
thing wrong is the traffic.

## 2. Alert (10 s)

On a cluster with Prometheus this arrives on its own (`deploy/monitoring/
prometheus-rules.yaml`, `HighErrorRate`, `for: 2m`). Without one, send the same
payload Alertmanager would:

```bash
curl -s -X POST localhost:8080/webhooks/alertmanager -H 'content-type: application/json' -d '{
  "version": "4", "status": "firing",
  "alerts": [{
    "status": "firing",
    "labels": {"alertname": "HighErrorRate", "severity": "critical",
               "service": "payments-api", "namespace": "demo"},
    "annotations": {"summary": "More than 20% of requests are failing"},
    "fingerprint": "demo-s5"
  }]}'
# {"created": ["inc-…"], "deduped": [], "firing": 1}
```

## 3. Investigate (5 s, no clicks)

The console selects the new incident. Point at the stages:

| | |
|---|---|
| 2 collect | 1 pod, 15 events, 0 restarts — and `metrics: probe` |
| 3 correlate | 3 fields changed: `image.tag 1.0.0 → 1.1.0` |
| 4 hypothesize | `code_regression (0.78)` |
| 5 capsule | 20 artefacts, integrity ok |

Then the hypothesis itself, with its evidence: *Pods are Ready but 100% of
replayed requests fail; the cluster looks healthy* — `[metrics/error_rate.json]`
`[summary.json#pods_ready]` `[changeset.json#image_changed]`.

If someone asks "how do you know 100%?" — click the metrics table: 20 requests,
20 errors, `source=probe`. If they ask "why not Prometheus?" — because this
cluster has none, and the probe is the same measurement stage 8 will use.

## 4. Reproduce (20 s)

Click **reproduce**. Stage 6 replays the *captured* manifest in
`cm-repro-<incident>`, isolated by quota, limitrange and a deny-all
NetworkPolicy, and waits 15 s before judging so a fresh NotReady pod cannot be
mistaken for the fault.

```
6 reproduce  done   code_regression reproduced in cm-repro-20261031-032209-5716
```

The namespace is deleted afterwards; the outcome is in `reproduction.json`.

## 5. Fix (10 s + approval)

Click **remediate**. Policy says `code_regression → rollback_release,
autonomy: approve`, so nothing happens yet:

```
7 remediate  pending  proposed rollback_release (policy autonomy=approve …)
```

Click **approve & apply**. Helm rolls the release back, then stage 8 re-measures
the same 20 requests:

```
7 remediate  done  rollback_release via helm: helm rollback payments-api -> revision 72
8 verify     done  pods Ready and 0% of 20 replayed request(s) fail (probe measurement)
```

Note what stage 8 did **not** do: it did not read readiness. Readiness was true
while every request failed, so certifying the fix from it would be circular.

## 6. Prove it (60 s)

**The report** — the report tab, or:

```bash
curl -s localhost:8080/incidents/<id>/report | head -40
```

**The gate** — may this capsule ship?

```bash
./scripts/gate.sh /tmp/cmdev2/capsules/<id>
#   [PASS] capsule.json readable: version 1
#   [PASS] evidence integrity: manifest.sha256 verified
#   [PASS] fault class established: code_regression (0.78)
#   [PASS] fault reproduced: code_regression reproduced in cm-repro-…
#   [PASS] fix verified: verified
# gate: open
```

**The capsule** — one file, verifiable without this service:

```bash
curl -sO localhost:8080/incidents/<id>/capsule.tar.gz
tar -xzf <id>.tar.gz -C /tmp && cd /tmp/<id> && sha256sum -c manifest.sha256
# report.md: OK … verify/metrics.json: OK
```

## 7. Optional: a second project (2 min)

The demo above is one project. To show that the same install handles another
system, deploy a second workload in another namespace and let its first deploy
register it:

```bash
kubectl create namespace orders
helm upgrade --install orders-api deploy/charts/payments-api -n orders \
  --set nameOverride=orders-api --wait
./scripts/ci-deploy.sh --release orders-api --namespace orders \
  --set nameOverride=orders-api          # twice: the second report makes the first last-good
```

`orders-api-orders` appears in the console's project picker with no probe. Point
its probe at the endpoint that actually fails (`Probe & policies`, or
`PATCH /projects/orders-api-orders`), press **Run setup check**, and the report
goes from red to "all wired". Then break *that* project with the S5 overlay and fire an
alert for `service=orders-api, namespace=orders`: it investigates, reproduces and
verifies against its own ledger and its own namespace allowlist, while the demo
project's incident list stays empty.

## 8. Optional: the auto path (30 s)

S1 shows a policy class that does not wait for a human, because restoring a
known-good image is reversible:

```bash
./scripts/ci-deploy.sh -f deploy/scenarios/_downtime.yaml \
                       -f deploy/scenarios/s1-image-pull.yaml
curl -s -X POST localhost:8080/webhooks/alertmanager -H 'content-type: application/json' \
  -d '{"version":"4","status":"firing","alerts":[{"status":"firing",
       "labels":{"alertname":"ImagePullFailing","severity":"critical",
                 "service":"payments-api","namespace":"demo"},
       "fingerprint":"demo-s1"}]}'
```

No approval button appears: `image_pull → revert_image, autonomy: auto` runs
immediately, and stage 8 still has to observe a healthy workload before the
incident is called resolved. Roughly 30 s from alert to gate.

## 9. Developer onboarding (2 min)

The part a developer does without an operator. Open the project page
(`#/projects/payments-api-demo`). The **Get set up** strip at the top lists the
three steps and jumps to each card; **Right now** below it is the live reading.

1. **Connect your repository.** Paste a repository (a clone URL works), branch
   `main`, workflow `deploy.yml`, a token with `repo` + `workflow`, and a webhook
   secret. Press **Connect repository**. The card flips to a summary: the
   normalised `owner/name`, what happens on each push, and — under
   **Webhook · step 2** — the URL to paste into GitHub → Settings → Webhooks
   (content type `application/json`, event `push`), with the signature state.
   The token is never shown again; **Connection details** holds it and the
   clear/refresh actions.
2. **Send a push.** With a real token and workflow this starts the deploy; with
   a fake one the card's **Test connection** and the push's `errors` both say
   `401`, and the commit is still recorded — a deploy that did not start is
   visible as such.

   ```bash
   BODY=$(python3 -c 'import json; print(json.dumps({"ref": "refs/heads/main",
     "repository": {"full_name": "acme/orders-api"},
     "head_commit": {"id": "b" * 40, "message": "fix(fees): stop multiplying by 100",
                     "author": {"name": "dev"}}}))')
   SIG="sha256=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac s3cret -r | cut -d' ' -f1)"
   curl -s -X POST localhost:8080/webhooks/github -H 'content-type: application/json' \
     -H 'x-github-event: push' -H "x-hub-signature-256: $SIG" -d "$BODY"
   ```

   The commit appears under **Recent pushes** within 15 s, and step 2 of the
   strip changes from "waiting for the first push" to "receiving pushes".
3. **Install the monitoring agent.** It is generated from this project: six
   alerts labelled `service=payments-api`, and the same `POST /charge` probe the
   pulse uses. The card lists the alert names, shows the
   `kubectl apply -f …` command, and downloads the file whose header carries the
   Alertmanager route it expects.

The **Right now** card is the measurement stages 2, 6 and 8 replay: one sentence
("All 20 test requests succeeded"), requests sent, failures and response time,
refreshed every 5 s while the page is open and stopped when you leave it.

## Reset between runs

```bash
./scripts/ci-deploy.sh            # healthy release (chart defaults)
./scripts/gate.sh …               # nothing to reset: every capsule is immutable
```

If a demo run ends mid-way, `./scripts/heal.sh` rolls the workload back one
revision (or `./scripts/heal.sh --revision N`) and reports it to the ledger as
`restored`: the broken revision is marked `failed` and the one you went back to
becomes `last_good`, so the next incident rolls back to a working release rather
than to the fault.
