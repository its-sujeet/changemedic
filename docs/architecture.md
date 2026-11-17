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
| Projects | Registry of `(service, namespace)` plus its probe, policy document and kubeconfig; the ledger, incidents and policy decisions are scoped to it | `changemedic/projects.py`, `changemedic/routers/projects.py` |
| Cluster clients | One `ApiClient` per project, so two concurrent investigations never share credentials | `changemedic/kube.py` |
| Deployment ledger | "What was the last known-good revision?" | `changemedic/ledger.py` |
| Correlator | Diffs current vs last-good rendered values, then scores fault classes and emits hypotheses with evidence refs (events are scoped to the pods that still exist) | `changemedic/changeset.py`, `changemedic/correlate/` |
| Capsule store | Writes `data/capsules/<id>/` + `manifest.sha256` | `changemedic/collectors/capsule.py` |
| Pipeline | Runs stages 2-5 on incident creation and stage 6 on demand | `changemedic/pipeline.py` |
| Reproduction | `cm-repro-<id>` namespace: quota, limit range, deny-ingress, TTL, manifest replay | `changemedic/reproduce.py` |
| Replay | Request replay defined by the project's probe; the same one used by measurement, reproduction and verification | `changemedic/replay.py` |
| Remediation | Policy decision → bounded action (helm rollback, or the last-good manifest when helm fails / is absent) → ledger row | `changemedic/remediation.py` |
| Report | Capsule → Markdown (also served at `GET /incidents/{id}/report`) | `changemedic/report.py` |
| Promotion gate | Integrity + fault class + verified fix; exit 1 when blocked | `changemedic/gate.py`, `scripts/gate.sh` |
| Metrics | Live traffic measurement: PromQL, or a bounded replay of the project's probe — the same request stages 6 and 8 run | `changemedic/metrics.py` |
| Console | Project picker and project page, incident list, timeline, hypotheses, metrics, report — one static file, no build step | `changemedic/static/index.html` (served at `/`) |
| Alert rules | `PrometheusRule` + Grafana dashboard for the demo workload | `deploy/monitoring/` |

## 3. Projects

One install watches many services. The unit is a **project**: one service in one
namespace. Everything that used to be a process setting is now per project:

| Field | Meaning |
|---|---|
| `id` | Slug used in every URL and in the `project` label of an alert |
| `service`, `namespace` | The pair the collector selects on and the ledger is keyed by |
| `kubeconfig` | Which cluster it lives in; empty means in-cluster / default kubeconfig |
| `probe_json` | The request that generates traffic for *this* service. Empty means "no traffic measurement", which the pipeline records as `unavailable` |
| `policies_json` | Its own policy document. A new project gets a **copy** of `deploy/policies.yaml` with `allowed_namespaces: [<its namespace>]` |

Registration happens three ways, and all of them produce the same row:

1. `POST /projects` — explicit, with an optional probe and policy document.
2. `POST /webhooks/deploy` — a deploy for an unregistered pair registers it, so
   pointing CI at ChangeMedic is the whole onboarding.
3. `POST /webhooks/alertmanager` — same, via the `service`/`namespace` labels, or
   the `project` label to name a project outright.

`investigate` calls `_project_for()` as well: an incident created before its
project existed is attached to a freshly registered project on the first stage
2 run, so there is no code path that executes under another project's ledger or
allowlist.

Why the copy and not a reference: a shared policy file would let adding one
project widen another project's guardrails the next time the file changed.
Copying makes the blast radius of an edit exactly one project.

Why clients are per project: the Kubernetes Python client keeps credentials in
module-global configuration, and `load_kube_config()` rewrites it for the whole
process. With two projects on two clusters, two concurrent investigations would
race between load and call. `changemedic/kube.py` builds a private
`ApiClient` per project instead and passes it to every typed client.

Scoping is applied at the query, not in the UI: `deployments`, `incidents` and
the ledger helpers (`latest_deployment`, `last_good_deployment`) all take a
`project_id`. Rows written before projects existed (`project_id=""`) are adopted
by `adopt_unassigned()` when the matching project is registered, so an upgrade
does not make history disappear.

## 4. Pipeline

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

## 5. Fault classes and evidence signatures

| Fault class | Primary evidence | Detected by |
|---|---|---|
| `image_pull` | pod condition `ImagePullBackOff`, event `Failed to pull image` | k8s state |
| `crash_loop` | container state `CrashLoopBackOff`, `lastState.terminated.exitCode` | k8s state |
| `oom_killed` | `lastState.terminated.reason=OOMKilled`, restart count | k8s state |
| `readiness_failure` | 0 ready endpoints, probe 404/503 in logs | k8s state |
| `code_regression` | 5xx rate up, pods Ready, no config change | **traffic replay** |

`code_regression` is the case that justifies the project: the cluster is
healthy, so state-based diagnosis finds nothing.

## 6. Isolation model

Reproduction runs in a **namespace on the same cluster**, not a second cluster:

- `ResourceQuota` (cpu 1, memory 1Gi, 10 pods) and `LimitRange`
- default-deny `NetworkPolicy`, egress allowed only to DNS
- label `changemedic.io/repro: "<incident-id>"`, TTL janitor deletes after
  `CM_REPRO_TTL_MINUTES`
- the runner refuses any namespace lacking the configured prefix *and* the label

This is portable (works on EKS, k3s, Minikube) and needs no cluster-admin beyond
namespace create/delete. Tradeoff: a node-level fault (disk full, kubelet
failure) could escape the blast radius. Out of scope; documented.

## 7. Portability contract

| Concern | Decision |
|---|---|
| Entry point | `scripts/install.sh [--kubeconfig PATH] [--storage-class NAME]` |
| Images | GHCR by tag/digest; `imagePullSecrets` supported for private packages |
| Storage | `ReadWriteOnce` PVC (`/data`), `CM_STORAGE_CLASS` per cluster; `s3` backend is an adapter stub |
| Networking | `ClusterIP` only; `kubectl port-forward` for access; no ingress required |
| Auth | in-cluster ServiceAccount via `docker-entrypoint.sh`-generated kubeconfig (`umask 077`: it carries the token) |
| Multi-project | One project per `(service, namespace)`; optional per-project `kubeconfig` for another cluster. `install.sh --extra-namespace NS` renders the operator `Role` and the guardrail allowlist for that namespace |
| State | SQLite on the PVC; `CM_DATABASE_URL` switches to Postgres |
| Scaling | 1 replica by design (`Recreate` strategy); the job queue is in-process |

## 8. Security posture (stated, not implied)

- RBAC is namespace-scoped for the watched workload; the repro ClusterRole is
  broad but guarded in code by prefix + label.
- Capsules store hashes and key names for secrets, never values.
- Remediation is restricted to `guard.allowedNamespaces`.
- `mode=observe` gives a read-only deployment for evaluation runs.

## 9. Roadmap state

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
| P9 projects | **done** — registry, per-project probe/policy/kubeconfig, ledger scoping, console project page, `GET /projects/{id}/check` |
