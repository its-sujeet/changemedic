# Evaluation

Five fault scenarios, run end to end against a live cluster on 2026-10-31 between
03:19 and 03:22 UTC. This file records what the system produced, not what it was
designed to produce; every row names the capsule that proves it.

## Setup

| | |
|---|---|
| Cluster | Minikube 1.38.1, Kubernetes v1.35.1, single node, 4 CPU / 6 GiB |
| Images | `changemedic-api:0.1.0`, `changemedic-payments-api:1.0.0` (correct), `:1.1.0` (fee regression) |
| Control plane | `CM_MODE=assist`, `CM_METRICS_SOURCE=auto`, `CM_POLICIES_PATH=deploy/policies.yaml` |
| Driver | `scripts/evaluate.py --run p8-d` |
| Raw results | `/tmp/cmdev2/eval/results.json` (also summarised below) |
| Capsules | `/tmp/cmdev2/capsules/<incident-id>/` |

Each scenario was produced the way a real one would be: a Helm release carrying
the fault, reported to the deployment ledger through `POST /webhooks/deploy`
(`scripts/ci-deploy.sh`, the same script CI uses), then an Alertmanager payload
with the alert name the `PrometheusRule` in `deploy/monitoring/` would raise.
Remediation was approved by the operator wherever the policy asked for it, and
nothing else was touched by hand.

The driver starts every scenario from a healthy release so that "last good" is
a real revision and not the previous scenario's failure.

## Results

| | S1 image pull | S2 crash loop | S3 OOMKilled | S4 readiness | S5 code regression |
|---|---|---|---|---|---|
| Fault injected | `image.tag: 1.1.0-does-not-exist` | `command: python -c "exit 1"` | `limits.memory: 32Mi` | `readinessProbe.path: /readyz-missing` | `image.tag: 1.1.0` (100x fee) |
| Alert | `ImagePullFailing` | `PodCrashLooping` | `PodOOMKilled` | `ServiceHasNoEndpoints` | `HighErrorRate` |
| Detected class | `image_pull` | `crash_loop` | `oom_killed` | `readiness_failure` | `code_regression` |
| Confidence | 0.92 | 0.74 | 0.91 | 0.71 | 0.78 |
| Evidence cited | `summary.json#waiting_reasons`, `events.json#Failed:Pod/…` | `summary.json#waiting_reasons`, `#restarts_total`, `events.json#BackOff:Pod/…` | `summary.json#terminated_reasons`, `#restarts_total`, `changeset.json#resource_edits` | `summary.json#pods_ready`, `deployment.json#progressing`, `events.json#Unhealthy:Pod/…` | `metrics/error_rate.json`, `summary.json#pods_ready`, `changeset.json#image_changed` |
| Traffic measurement | unavailable (pods never Ready) | unavailable | unavailable | unavailable | `probe`, `error_rate=1.0` of 20 |
| Reproduction | confirmed | confirmed | confirmed | confirmed | confirmed |
| Policy | `autonomy=auto` → `revert_image` | `autonomy=approve` → `rollback_release` | `autonomy=approve` → `patch_resources` | `autonomy=approve` → `rollback_release` | `autonomy=approve` → `rollback_release` |
| Executed as | `helm rollback → rev 60` | `helm rollback → rev 63` | `helm rollback → rev 66` (resources restored) | `helm rollback → rev 69` | `helm rollback → rev 72` |
| Stage 8 verdict | pods Ready, no failure signature | pods Ready, no failure signature | pods Ready, no failure signature | pods Ready, no failure signature | pods Ready and 0% of 20 replayed requests fail (probe) |
| Final status | `resolved` | `resolved` | `resolved` | `resolved` | `resolved` |
| Promotion gate | open | open | open | open | open |
| Capsule | `inc-20261031-031935-9080` | `inc-20261031-032010-6585` | `inc-20261031-032054-f416` | `inc-20261031-032131-fc58` | `inc-20261031-032209-5716` |
| Artifacts | 18 | 20 | 18 | 19 | 20 |

All five capsules verify (`sha256sum -c manifest.sha256`), all five gates open,
and every `verification.verified` was produced by stage 8 observing the cluster,
not by the action reporting success.

## Timings

Measured by the driver, from the webhook call to the gate; the investigation
poll is 3 s, so "detected" is an upper bound rather than a precise figure.

| | Detected | Reproduced | Fixed + verified | Total |
|---|---|---|---|---|
| S1 image pull | 3 s | 18 s | 7 s | 28 s |
| S2 crash loop | 3 s | 24 s | 12 s | 39 s |
| S3 OOMKilled | 3 s | 18 s | 12 s | 33 s |
| S4 readiness | 3 s | 18 s | 6 s | 27 s |
| S5 code regression | 3 s | 18 s | 9 s | 30 s |

18 s of every reproduction is the settle window (`CM_REPRO_SETTLE_SECONDS=15`)
plus one poll: a fresh namespace always starts NotReady, so the revision is not
judged until the readiness probe has had time to pass. S2 takes 6 s longer
because the container needs a second restart before `CrashLoopBackOff` appears
in the new namespace.

## What the five rows demonstrate

**S1 is the only scenario that acts without a human.** `revert_image` is marked
`autonomy: auto` in `deploy/policies.yaml` because restoring a previously
known-good image is reversible and provably safe; every other class waits. The
policy file, not the code, decides that — the same run in `CM_MODE=auto` would
approve nothing and act on all five.

**S3 shows why the change set matters.** The correlator did not just report
"the container was OOMKilled"; it reported *after 2 resource edits:
limits.memory 256Mi → 32Mi; requests.memory 64Mi → 16Mi*, because it diffs the
rendered values of the failing revision against the last-good one. The cluster
tells you what happened; the ledger tells you what changed.

**S4 is the only row where the deployment condition is the evidence.** Pods were
Running, restart count 0, no crash — only `pods_ready < pods_total` plus
`progressing` and `Unhealthy` probe events distinguish it from a healthy
rollout. It also has the lowest pod-state confidence (0.71).

**S5 is the case monitoring alone cannot explain.** Pods Running and Ready, no
restarts, no warning events, service has endpoints. The only evidence is
traffic: 20 replayed `POST /charge` requests, 20 of which returned 500. The
hypothesis cites `metrics/error_rate.json`, and stage 8 re-measured the same
path after the rollback (`0%` of 20) instead of reading readiness — which was
true the whole time and would have "verified" the broken revision.

**Confidence ranks, it does not measure.** The values 0.71–0.92 are constants in
`correlate/engine.py`; their only job is ordering hypotheses. S2 (0.74) scored
lower than S3 (0.91) because the crash-loop rule cannot cite the change set the
way the OOM rule cites the memory edit, not because the diagnosis was weaker.

## Limitations and threats to validity

1. **The alert was fired by the driver, not by Prometheus.** ChangeMedic's
   timing starts at the webhook. `deploy/monitoring/prometheus-rules.yaml`
   declares `for: 1m`–`2m` on these alerts, so on a cluster with a real
   Prometheus every number in the timing table would grow by that window. The
   table measures the response, not the detection.
2. **The Prometheus path is unit-tested, not exercised here.** This cluster has
   no monitoring stack, so `CM_METRICS_SOURCE=auto` always fell through to the
   probe. `prometheus_reading()` is covered against a fake query API
   (`tests/test_metrics.py`), including the case where Prometheus has no series
   — but no real PromQL was evaluated during this evaluation.
3. **The probe is a business call.** It sends 20 real `POST /charge` requests of
   5000. `payments-api` is stateless, so that is harmless here; in a real
   payments system replaying charges is not acceptable, and the honest
   production configuration is Prometheus or a dedicated synthetic endpoint.
   The interface does not change — `metrics.collect()` returns the same reading
   either way.
4. **Four of five capsules have no traffic numbers.** S1–S4 record
   `metrics_source=unavailable` with the reason ("only 0/1 pod(s) Ready"), because
   the probe is skipped when pods are not serving. That is deliberate — a replay
   against a CrashLooping pod measures the rollout, not the code — but it means
   only S5 is verified from traffic. For the other four, readiness convergence
   is a weaker signal than a measurement, and the capsule says so.
5. **Reproduction is a warning, not a block.** The gate opens on
   `verification.verified` alone; an incident that could not be reproduced is
   still promotable if the fix was observed working. All five reproduced in this
   run, so that branch was not exercised. It is a deliberate trade — refusing to
   promote an unreproducible incident would strand the operator on a fault they
   already fixed — but it is a hole a reviewer should know about.
6. **Confidence is not calibrated.** No labelled dataset exists to calibrate
   against; the numbers encode rule specificity and how much of the evidence
   agrees. Treat them as a ranking, not a probability.
7. **Every remediation ended as `helm rollback`.** Even `patch_resources`
   executed a rollback, because Helm owns the resource fields and a direct API
   write would break the next `helm upgrade` with a field-owner conflict. The
   direct-write fallback (`_patch_resources`, `_apply_manifest`) exists for
   clusters without Helm and is unit-tested, but was not exercised here. There is
   also no forward fix: ChangeMedic restores a known-good revision, it does not
   author the corrected one.
8. **The ledger assumes the previous deployment was healthy.** `record_deployment`
   marks the newest row `is_last_good` when the next deploy arrives; it does not
   check that the previous release actually converged. The driver works around
   this by starting every scenario from a healthy release, but a CI pipeline
   that ships two bad releases in a row would roll back to the first bad one. A
   rollback performed by hand does retire the row: `heal.sh` reports itself with
   `status: restored` (see `record_deployment` and `tests/test_ledger.py`).
9. **One cluster, one distribution.** Everything here ran on Minikube 1.35.1.
   The EKS path in `deploy/eks/` is documented but was not exercised (see
   `docs/status.md`), so portability is argued from `helm lint`/`helm template`
   and the absence of Minikube-only features, not measured.
10. **One cluster, one replica, sequential.** `max_concurrent_remediations: 1` is a
   guardrail, not a measurement; nothing here says what happens with two
   incidents at once. There is no load test, no multi-node scheduling test, and
   the control plane is a single pod with SQLite.
11. **Event scoping is by object name.** Events are filtered to the pods of the
    current snapshot plus the workload (`collectors/k8s.py:relevant_events`), so
    earlier incidents' pods no longer appear as evidence. Events attached to the
    Deployment object itself are kept regardless of age, so a stale
    `ScalingReplicaSet` can still appear.

## Reproducing this evaluation

```bash
# cluster + images + install (see README), API on :8080 with CM_MODE=assist
./scripts/cluster-up.sh && ./scripts/build-images.sh && ./scripts/install.sh

CM_DATA_DIR=/tmp/cmdev2 CM_DATABASE_URL=sqlite:////tmp/cmdev2/cm.db \
CM_MODE=assist CM_POLICIES_PATH=deploy/policies.yaml \
  .venv/bin/uvicorn changemedic.main:app --app-dir services/changemedic-api \
  --host 127.0.0.1 --port 8080

.venv/bin/python scripts/evaluate.py --run p8-local \
  --out /tmp/cmdev2/eval/results.json

./scripts/gate.sh /tmp/cmdev2/capsules/<incident-id>
```

`scripts/evaluate.py` deploys, waits for the fault to be visible, fires the
alert, drives the four API calls, approves when the policy asks, and records the
gate result for each scenario — it writes after every scenario, so an interrupted
run keeps the rows it finished.
