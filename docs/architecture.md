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

## 4. Developer onboarding

A project can be registered by an operator (`POST /projects`) and still be
useless to the developer who owns the service: nothing records their pushes, and
nothing on their deployment sends an alert that names them. Three endpoints close
that gap, all per project, all in `routers/integrations.py`.

### Repository connection

`GitHubConnection` stores `repo`, `branch`, `workflow`, a token and an HMAC
secret. The token is **write-only through the API** (`has_token` is all the
console sees), and `PUT` is tri-state: omitted keeps what is stored, `""` clears
it, a value replaces it. That is not a detail — the console never receives the
value, so "save the rest of the form" must not mean "delete the credential".
Repository names normalise from `owner/name`, a clone URL, an SSH remote or a
browser URL; a workflow normalises to a file name, because GitHub dispatches by
name and never by path.

`POST /projects/{slug}/github/test` reads the repository with the stored token
and records the answer, so the card can show *why* a connection failed (401 is a
bad token, 404 is a token that cannot see a private repo) instead of a generic
failure.

### The push receiver

`POST /webhooks/github` resolves the project by `repository.full_name`, verifies
`X-Hub-Signature-256` against that connection's secret (falling back to
`CM_GITHUB_SECRET`), and then:

1. writes the head commit to `commits` — evidence, **not** a deploy;
2. if `dispatch` and `workflow` and a token are present, calls
   `workflow_dispatch` for the branch.

A push with no token is recorded and skipped with a reason, not reported as an
error: recording only is a supported mode. A repository nobody connected is
answered `200 {"ignored": …}`; a bad signature is `401` before anything is
written. One repository may feed several projects (a monorepo split by namespace)
— every matching connection is served.

The ledger is deliberately not written here. Only CI knows the Helm revision that
reached the cluster, and it reports that to `POST /webhooks/deploy`; a commit is
an input to that story, not a replacement for it. That is why an incident can say
"commit `bbbbbbb` was pushed 40 s before revision 7 rolled out".

### The agent

`agent.py` renders one applyable manifest per project: a `PrometheusRule` and a
probe `ConfigMap`, both scoped by `app.kubernetes.io/name` — the same label the
collector selects pods with. The alert expressions join `kube_pod_labels` instead
of summing a whole namespace, and each alert carries `service` and `namespace` in
its labels, which is what makes Alertmanager able to route it to the right
project in an install that watches several services in one namespace. The
manifest is generated from the project, so the probe in the file and the probe
that runs are the same document by construction.

### The pulse

`GET /projects/{slug}/pulse` performs one bounded replay of the project's probe
and returns the same reading shape the pipeline uses. It is cached for 5 s
in-process so a page polling every 5 s cannot queue probes; the console polls
only while the project page is open and clears its timer on navigation. A project
without a probe answers `available: false` with the reason — the same honesty
stage 2 applies. The console turns the reading into one sentence and three
numbers (requests sent, failed, response time), because "error rate 0.0%" answers
a question nobody asked.

### Access control and observability of the control plane

Authentication is a mode, not a fork in the code. `auth.py` returns a synthetic
admin actor when `CM_AUTH_ENABLED=false` and otherwise resolves a server-side
session (SHA-256-hashed token in the DB, HttpOnly cookie, CSRF echo on writes).
Routers depend on `get_actor`/`csrf_guard`; project and incident lookups go
through `assert_project`/`visible_project_ids`, so a client's 404 for another
team's project is the same answer whether the project exists or not. Bootstrap
admin, invite-only signup, user/project membership, disable flags and an audit
log complete the surface. GitHub tokens and HMAC secrets are encrypted at rest
by `crypto.py` (Fernet; key from `CM_TOKEN_ENCRYPTION_KEY` with a 0600 local
fallback) and decrypted only at the GitHub API seam.

`telemetry.py` adds bounded-label Prometheus counters to the existing process
metrics. The HTTP middleware records route *templates*, not paths with ids, so
cardinality stays flat; pipeline and remediation counters are incremented at the
existing state transitions. The chart can emit a `ServiceMonitor`, and the two
Grafana dashboards split the admin view (control-plane health) from the client
view (project traffic, deploys, commits, incidents) by locked dashboard
variables.

## 5. Pipeline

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

## 6. Fault classes and evidence signatures

| Fault class | Primary evidence | Detected by |
|---|---|---|
| `image_pull` | pod condition `ImagePullBackOff`, event `Failed to pull image` | k8s state |
| `crash_loop` | container state `CrashLoopBackOff`, `lastState.terminated.exitCode` | k8s state |
| `oom_killed` | `lastState.terminated.reason=OOMKilled`, restart count | k8s state |
| `readiness_failure` | 0 ready endpoints, probe 404/503 in logs | k8s state |
| `code_regression` | 5xx rate up, pods Ready, no config change | **traffic replay** |

`code_regression` is the case that justifies the project: the cluster is
healthy, so state-based diagnosis finds nothing.

## 7. Isolation model

Reproduction runs in a **namespace on the same cluster**, not a second cluster:

- `ResourceQuota` (cpu 1, memory 1Gi, 10 pods) and `LimitRange`
- default-deny `NetworkPolicy`, egress allowed only to DNS
- label `changemedic.io/repro: "<incident-id>"`, TTL janitor deletes after
  `CM_REPRO_TTL_MINUTES`
- the runner refuses any namespace lacking the configured prefix *and* the label

This is portable (works on EKS, k3s, Minikube) and needs no cluster-admin beyond
namespace create/delete. Tradeoff: a node-level fault (disk full, kubelet
failure) could escape the blast radius. Out of scope; documented.

## 8. Portability contract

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

## 9. Security posture (stated, not implied)

- RBAC is namespace-scoped for the watched workload; the repro ClusterRole is
  broad but guarded in code by prefix + label.
- Capsules store hashes and key names for secrets, never values.
- Remediation is restricted to `guard.allowedNamespaces`.
- `mode=observe` gives a read-only deployment for evaluation runs.
- The GitHub token and per-connection webhook secret are stored in the
  control-plane database and never returned by the API, but they are not
  encrypted at rest: anyone who can read the PVC has them. Use a fine-grained
  token limited to the one repository and the `contents`/`actions` permissions
  the workflow needs. A connection with no secret accepts an unverified push and
  says so in the console; set one, or `CM_GITHUB_SECRET`, wherever the endpoint
  is reachable by anything but GitHub.

## 10. Roadmap state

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
| P10 developer onboarding | **done** — repository connection + webhook push receiver, generated agent manifest, live pulse, three-step console setup |
