# Architecture

## 1. The claim

Existing monitoring answers *"is it broken?"*. ChangeMedic answers
*"what changed, can I prove it, and does the fix work?"* — and it produces an
artifact (the **Incident Capsule**) that another engineer can verify without
trusting the tool.

Three properties make that defensible:

1. **Provenance** — every conclusion points at an evidence file and a line.
2. **Reproduction** — the failure is re-created in a disposable namespace, so
   the diagnosis is not a guess.
3. **Verification** — the fix is accepted only if the *same* replay that failed
   now passes, and only if the regression suite still passes.

## 2. Components

| Component | Responsibility | Code |
|---|---|---|
| Ingest | Deployment webhook (CI) and Alertmanager webhook | `changemedic/routers/webhooks.py` |
| Deployment ledger | "What was the last known-good revision?" | `changemedic/ledger.py` |
| Correlator | Diffs current vs last-good rendered values, then scores fault classes and emits hypotheses with evidence refs (events are scoped to the pods that still exist) | `changemedic/changeset.py`, `changemedic/correlate/` |
| Capsule store | Writes `data/capsules/<id>/` + `manifest.sha256` | `changemedic/collectors/capsule.py` |
| Pipeline | Runs stages 2-5 on incident creation and stage 6 on demand | `changemedic/pipeline.py` |
| Reproduction | `cm-repro-<id>` namespace: quota, limit range, deny-ingress, TTL, manifest replay | `changemedic/reproduce.py` |
| Replay | Shared `/charge` load generator used by reproduction and verification | `changemedic/replay.py` |
| Remediation | Policy decision → bounded action (helm rollback / manifest apply / resource restore) → ledger row | `changemedic/remediation.py` |
| Report | Capsule → Markdown (also served at `GET /incidents/{id}/report`) | `changemedic/report.py` |
| Promotion gate | Integrity + fault class + verified fix; exit 1 when blocked | `changemedic/gate.py`, `scripts/gate.sh` |
| Metrics | Live traffic measurement: PromQL, or a bounded probe of the same `/charge` replay stages 6 and 8 use | `changemedic/metrics.py` |
| Console | Incident list, timeline, hypotheses, metrics, report — one static file, no build step | `changemedic/static/index.html` (served at `/`) |
| Alert rules | `PrometheusRule` + Grafana dashboard for the demo workload | `deploy/monitoring/` |

## 3. Pipeline

```
trigger ─► collect ─► correlate ─► hypothesize ─► capsule ─► reproduce ─► remediate+verify ─► report
   <1s      5-15s        <1s           <1s          <1s       60-180s          60-120s          <1s
```

Stages are rows in `stage_events`, so progress survives a restart and the UI can
show exactly where an incident is stuck. Stage names are fixed:

`trigger, collect, correlate, hypothesize, capsule, reproduce, remediate_verify, report`

### Why the ledger matters

`deployments` stores every CI-reported deploy with image digest, chart version,
values hash and commit. On ingest, the superseded deployment is marked
`is_last_good=true` (it survived until it was replaced). The correlator then
diffs *current* against *last-good* — which is what turns a 40-line log into
"memory limit went 256Mi → 32Mi, four minutes before the first OOMKilled".

Every change goes through one endpoint, `POST /webhooks/deploy`, and
`scripts/report-deploy.sh` is the only client: `ci-deploy.sh` calls it with
`status: deployed`, the control plane with `changemedic/helm`, and a manual
`heal.sh` with `status: restored`. A `restored` report marks the release it
replaced `failed` instead of promoting it, so a hand-rolled rollback cannot
leave a broken revision as the next rollback target.

## 4. Fault classes and evidence signatures

| Fault class | Primary evidence | Detected by |
|---|---|---|
| `image_pull` | pod condition `ImagePullBackOff`, event `Failed to pull image` | k8s state |
| `crash_loop` | container state `CrashLoopBackOff`, `lastState.terminated.exitCode` | k8s state |
| `oom_killed` | `lastState.terminated.reason=OOMKilled`, restart count | k8s state |
| `readiness_failure` | 0 ready endpoints, probe 404/503 in logs | k8s state |
| `code_regression` | 5xx rate up, pods Ready, no config change | **traffic replay** |

`code_regression` is the case that justifies the project: the cluster is
healthy, so state-based diagnosis finds nothing.

## 5. Isolation model

Reproduction runs in a **namespace on the same cluster**, not a second cluster:

- `ResourceQuota` (cpu 1, memory 1Gi, 10 pods) and `LimitRange`
- default-deny `NetworkPolicy`, egress allowed only to DNS
- label `changemedic.io/repro: "<incident-id>"`, TTL janitor deletes after
  `CM_REPRO_TTL_MINUTES`
- the runner refuses any namespace lacking the configured prefix *and* the label

This is portable (works on EKS, k3s, Minikube) and needs no cluster-admin beyond
namespace create/delete. Tradeoff: a node-level fault (disk full, kubelet
failure) could escape the blast radius. Out of scope; documented.

## 6. Portability contract

| Concern | Decision |
|---|---|
| Entry point | `scripts/install.sh [--kubeconfig PATH] [--storage-class NAME]` |
| Images | GHCR by tag/digest; `imagePullSecrets` supported for private packages |
| Storage | `ReadWriteOnce` PVC (`/data`), `CM_STORAGE_CLASS` per cluster; `s3` backend is an adapter stub |
| Networking | `ClusterIP` only; `kubectl port-forward` for access; no ingress required |
| Auth | in-cluster ServiceAccount via `docker-entrypoint.sh`-generated kubeconfig |
| State | SQLite on the PVC; `CM_DATABASE_URL` switches to Postgres |
| Scaling | 1 replica by design (`Recreate` strategy); the job queue is in-process |

## 7. Security posture (stated, not implied)

- RBAC is namespace-scoped for the watched workload; the repro ClusterRole is
  broad but guarded in code by prefix + label.
- Capsules store hashes and key names for secrets, never values.
- Remediation is restricted to `guard.allowedNamespaces`.
- `mode=observe` gives a read-only deployment for evaluation runs.

## 8. Roadmap state

| Phase | State |
|---|---|
| P0 skeleton | **done** — app, charts, scripts, API, ledger |
| P1 ledger + webhooks | **done** — deploy/alert ingest, dedupe, background investigation |
| P2 collectors + capsule | **done** — pods, events, deployment state, redacted env, logs, sealed manifest |
| P3 correlator + report | **done** — change set over rendered values, ranked hypotheses with evidence refs, Markdown report |
| P4 reproduction | **done** — isolated namespace, manifest replay, fault-signature assertion |
| P5 remediation + verification | **done** — policy → action → ledger → verification |
| P6 report + CI gate | **done** — `report.py`, `changemedic.gate`, CI `gate` job |
| P7 metrics + console | **done** — `metrics.py`, `/` console, `deploy/monitoring/` |
| P8 evaluation | **done** — `scripts/evaluate.py`, `docs/evaluation.md` (S1–S5 on Minikube) |
