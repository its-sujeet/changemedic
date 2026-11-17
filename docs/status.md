# Status / resume note

Last updated: 2026-11-16

## Where the project is

**P0 skeleton**, **P1 ledger + webhooks**, **P2 collectors + capsule** and
**P3 correlator**, **P4 reproduction**, **P5 remediation + verification**, **P6
report + promotion gate**, **P7 metrics + console**, **P8 evaluation** and **P9
projects** are done and verified on a live Minikube cluster. Everything below was
observed, not assumed; `docs/evaluation.md` holds the five-scenario run.

## Verified working

| Check | Result |
|---|---|
| `pytest services` | 172 passed |
| `ruff check .` | clean |
| `helm lint` both charts | pass |
| `helm template` for S1–S5 overlays | pass |
| `./scripts/install.sh` on Minikube 1.35 | payments-api 1/1, changemedic 1/1, PVC bound |
| `POST /webhooks/deploy` | 201, ledger row with image/rev/commit/rendered values |
| `POST /webhooks/alertmanager` | creates incident, 8 stage rows, dedupes repeat, queues investigation |
| **P3 end-to-end (S3 OOM)** | alert → `investigated` in 0.4 s, `fault_class=oom_killed`, `confidence=0.91` |
| **P3 change set** | `resources.limits.memory 256Mi → 32Mi`, `resources.requests.memory 64Mi → 16Mi`, 2 edits, 0 noise fields |
| **P3 hypothesis wording** | "Container killed for exceeding its memory limit after 2 resource edits: limits.memory 256Mi -> 32Mi; …" |
| **P3 capsule** | 10 artefacts, `verify-capsule.sh` → `OK … 10 files verified` |
| **P4 reproduction (S3)** | `cm-repro-<id>` created, failing revision re-applied, `OOMKilled` seen in 6 s, namespace deleted, capsule `reproduction.status=confirmed`, 11 files verified |
| **P4 replay path** | `service_url` + `replay_charge` through a `kubectl port-forward`: 10/10 requests, 0 errors against the healthy revision |
| **P5 full loop (S3)** | alert → investigated (0.91) → reproduced → `awaiting_approval` → `POST /apply` → helm rollback to rev 18 → stage 8 `verified=true`, incident `resolved` |
| **P5 ledger after remediation** | failing rev 19 marked `failed`, rollback recorded as rev 18 by `changemedic/helm` with values + manifest |
| **P5 no CI conflict** | the next `ci-deploy.sh` after a `changemedic/helm` rollback succeeds (rev 21) |
| **P6 report** | `GET /incidents/<id>/report` renders the whole capsule as Markdown; `report.md` is written by the pipeline and covered by the seal |
| **P6 gate (real capsule)** | `./scripts/gate.sh` on the S3 capsule → `gate: open` (5 checks pass) |
| **P6 gate (blocks)** | the same capsule with `verification.verified=false` → `gate: blocked`, exit 1; an incident with no hypothesis → blocked |
| **P7 dashboard** | `GET /` serves the console (no CDN, no build step): list, timeline, hypotheses with evidence refs, metrics, reproduction, remediation, rendered report |
| **P7 metrics (probe)** | S5 run: stage 2 replayed 20 requests, measured `error_rate=1.0`, wrote `metrics/error_rate.json` (`source=probe`), p95 55 ms |
| **P7 live code_regression** | alert → `code_regression` (0.78) from live traffic alone, evidence `metrics/error_rate.json` + `changeset.json#image_changed` |
| **P7 traffic verification** | stage 8 after the rollback: "pods Ready and 0% of 20 replayed request(s) fail (probe measurement)", `verify/metrics.json` sealed |
| **P7 S5 full loop** | alert → investigate (0.78) → reproduce (confirmed) → `awaiting_approval` → apply → rollback to rev 22 → `resolved`, `verified=true`, gate `open` |
| **P8 five scenarios** | S1–S5 each: fault deployed via `ci-deploy.sh` → alert → correct class → reproduction confirmed → checked action → `resolved`, gate open (`docs/evaluation.md`) |
| **P8 timing** | detection ≤3 s after the webhook (poll floor), reproduction 18–24 s, action + verification 6–12 s per incident |
| **P8 event scoping** | a capsule now cites only the current pods (S1: 1 event ref, was 3 duplicates from earlier incidents) |
| **P8 capsule archive** | `GET /incidents/{id}/capsule.tar.gz` → 6.2 KB, 20 files, unpacked and `sha256sum -c manifest.sha256` all OK |
| **P8 manual heal reported** | `break.sh s3-oom` → rev 79 row `deployed`; `heal.sh` → rev 79 marked `failed`, rev 80 recorded `healthy` + `is_last_good`; the next incident reads the healed revision as `last_good` |
| **S5 code regression** | pods Ready at v1.1.0, `/charge` 500, `replay.py` 100% error → fail |
| **S5 after `scripts/heal.sh`** | `replay.py` 0% error → pass (fix proven) |
| **S1/S2/S4** | image pull, crash loop, zero ready endpoints all reproduced as designed |

All five scenarios are proven to fail in the intended way, and the demo
workload was rolled back to a healthy revision afterwards (replay 0% errors).

## Pipeline as it exists now

`POST /webhooks/alertmanager` (or `POST /incidents`) → incident row + 8 stage
rows → `BackgroundTasks` runs `pipeline.investigate_incident`:

| Stage | What it does | Where |
|---|---|---|
| 1 trigger | records source, alert name, fingerprint | `routers/webhooks.py` |
| 2 collect | pods, events, deployments, logs (`--previous` + current), **live traffic metrics** | `pipeline.default_collector`, `metrics.py` |
| 3 correlate | diffs rendered values, last-good vs current revision | `changeset.build_change_set` |
| 4 hypothesize | 5 fault-class rules, ranked, each with capsule refs | `correlate.correlate` |
| 5 capsule | writes `data/capsules/<id>/` + `manifest.sha256`, verifies | `collectors/capsule.py` |
| 6 reproduce | isolated namespace, re-apply the captured manifest, assert the same fault class | `reproduce.py` |
| 7 remediate | policy decision → bounded action → ledger row | `remediation.py` |
| 8 verify | polls for the fault signature; re-measures traffic for a `code_regression` | `remediation.py` |
| console | incident list, detail, capsule report at `GET /` | `static/index.html` |
| report | renders the capsule to `report.md`, also served at `GET /incidents/{id}/report` | `report.py` |

The change set compares *rendered Helm values captured at deploy time*, so a
hypothesis can name the field that moved rather than the symptom. Fields that
exist on one side only (chart defaults being filled in) are reported separately
as `added`/`removed` and never inflate `change_count`.

## Key implementation notes (learned the hard way)

1. **Pod-level `securityContext` cannot carry `capabilities`.** It is a
   container-level field; the first deploy failed with
   `field not declared in schema`. Split into `podSecurityContext` /
   `containerSecurityContext` (done).
2. **Default rolling update hides faults.** With `maxSurge: 1` one healthy
   replica keeps serving, so S3/S4 look green from outside. Scenarios are now
   applied together with `deploy/scenarios/_downtime.yaml`
   (`maxSurge: 0`, `maxUnavailable: 1`) by `scripts/break.sh`.
3. **`kubectl port-forward svc/...` dies when the pod is replaced.** Use a fresh
   port for each post-deploy check, or hit the service from inside the cluster.
4. **S5 tuning:** `MAX_TOTAL=10000`, replay `amount=5000`. Correct fee 2.5% →
   5125 (pass); buggy 100x fee → 17500 (500). This pairing is deliberate — do
   not change one without the other.
5. **`helm upgrade` reuses the previous release's values** unless you say
   otherwise. `scripts/ci-deploy.sh` therefore passes `--reset-values`: a release
   must be fully described by the values in that invocation, or the ledger
   records a configuration nobody chose (observed: a healthy "rollback" deploy
   that silently kept `memory: 32Mi`).
6. **A direct API write breaks `helm upgrade`.** Changing
   `resources.limits.memory` through the API records this client as a field
   manager; Helm 4 then refuses the next upgrade with
   `conflict with "OpenAPI-Generator"`. `ci-deploy.sh` now passes
   `--force-conflicts`, and remediation prefers `helm rollback` so the release
   stays the source of truth.
7. **`helm get values` ≠ `helm get values --all`.** The first returns user
   overrides only, the second the whole effective document. Mixing them across
   two ledger rows produced a 38-field "change set" of chart defaults. Always
   `--all`; the change set additionally separates `edited` from `added`.
8. **The ledger's revision must be the Helm revision** (`helm status -o json`
   `.version`), not the Deployment's `deployment.kubernetes.io/revision`
   annotation. They diverge as soon as a release is rolled back.
9. **`minikube image load <ref>` does not overwrite an existing tag.** The build
   succeeds, the load reports success, `minikube image ls` even lists the tag —
   and the node still runs the old image, so a rebuild looks applied while the
   pod serves the previous build. `build-images.sh` now `docker save`s to a tar
   and loads that, which does replace the tag.
10. **A reproduction namespace always starts NotReady.** Judging the re-applied
   revision after two 3 s polls called every S5 reproduction a
   `readiness_failure` before the readiness probe's initial delay had passed.
   `ReproductionPlan.settle_seconds` (15 s, above
   `initialDelay + period x failureThreshold`) now gates *any* verdict.
11. **The browser reads a naive datetime as local time.** The API serialises
   `2026-10-31T02:17:53` with no zone, so IST read it as 6 h old. The console
   appends `Z` when a timestamp carries no offset.
12. **Verifying a code regression from readiness is circular.** Readiness was
   true while every request failed. Stage 8 now re-measures traffic for
   `code_regression` and refuses to certify without a measurement.
13. **A namespace's events belong to every incident that came before.**
   `list_namespaced_event` returns an hour of history, so S4's evidence cited
   `Unhealthy: Pod/payments-api-f57ffdb55-…` from an earlier run. Events are now
   filtered to the pods in the snapshot plus the workload (`relevant_events`),
   and identical events are collapsed in `event_digest` — three copies of the
   same `Failed` line made a hypothesis look better supported than it was.
14. **SQLite files are fragile across restarts.** Killing a uvicorn that holds
   `cm.db` and deleting the file underneath leaves the old process writing to a
   deleted inode; the replacement then fails to bind `:8080` and you debug the
   wrong process. Kill the listener, then start.

## P4 — reproduction (done)

`POST /incidents/{id}/reproduce` → 202, background `reproduce_incident`:

1. `plan_reproduction` (pure) reads the ledger's failing revision and its
   captured `helm get manifest` — **not** a re-render of today's chart — and
   refuses with explicit reasons if there is no manifest, no fault class,
   `mode=observe`, or the namespace is outside the guardrail set.
2. `KubeRunner` creates `cm-repro-<incident-suffix>` with `ResourceQuota`
   (pods 4, cpu 1, mem 512Mi), a `LimitRange` for defaults, a default-deny
   ingress `NetworkPolicy`, and TTL annotations.
3. The manifest is re-applied namespace-rewritten, with Helm bookkeeping
   annotations and cluster-scoped kinds stripped.
4. It polls until the same fault class is seen **twice** (a pod is briefly
   NotReady during any rollout) or the deadline expires, then compares against
   the hypothesis: `confirmed`, `not_reproduced`, `error`, or `blocked`.
5. The namespace is deleted in a `finally`, and the outcome lands in stage 6,
   `reproduction.json`, and `capsule.json#reproduction` — the capsule is
   re-sealed, so evidence written after stage 5 is still integrity-checked.

`code_regression` cannot be seen in pod state, so its plan carries a replay
spec; `changemedic/replay.py` is now the shared implementation used by
`e2e/replay.py`, stage 6 and (next) stage 8.

Guards: one reproduction at a time (`threading.Lock`), `wait_seconds` deadline
(90 s), TTL annotation for external reapers, and no reproduction in
`mode=observe`.

## P5 — remediation and verification (done)

`POST /incidents/{id}/remediate` plans from the policy file; `POST
/incidents/{id}/apply` executes a proposal a human approved.

1. `policies.decide` is the only place that answers *may we act*; the fault class
   picks the policy (`revert_image` auto, `rollback_release` / `patch_resources`
   approve).
2. `plan_remediation` turns that into a bounded action and refuses with reasons:
   no last-good manifest, no executor for the action, `mode=observe`, or a
   resource restore above the policy ceiling.
3. `KubeExecutor` prefers Helm when a release exists (`helm rollback <rev>`),
   because these objects are Helm-managed; direct API writes are the fallback and
   are documented as creating a field-manager entry.
4. The action is recorded in the ledger, and the deployment it replaced is marked
   `failed` — otherwise the generic "previous release was healthy" rule would
   make a known-broken revision the next rollback target. A rollback performed by
   hand (`scripts/heal.sh`) takes the same path: it reports itself with
   `status: restored`, which retires the broken row and records the restored
   revision as last-good, because it never went through the control plane.
5. Stage 8 polls the fault signature and only then sets `verified=true`; the
   result is written to `remediation.json`, `capsule.json#verification`, and the
   capsule is re-sealed.

Remaining gap: `auto_revert_on_failed_verification` is parsed but not acted on,
and `code_regression` verification uses the signature only — the replay hook is
in place (`replay.py`) but only exercised when a plan carries a replay spec.

## P6 — report and promotion gate (done)

1. `report.py` renders a capsule to Markdown: verdict line, timeline, deployments,
   field-level change set (edits separated from chart defaults), evidence table,
   ranked hypotheses with their evidence refs, reproduction, remediation,
   verification, and the integrity check. It is pure over the capsule directory,
   so the API, the CLI and CI print the same document.
2. `GET /incidents/{id}/report` serves it as `text/markdown`; the pipeline writes
   `report.md` into the capsule after stages 5, 6 and 8 and re-seals.
3. `changemedic/gate.py` + `scripts/gate.sh` decide promotion: capsule readable,
   `manifest.sha256` verifies, a fault class was established, and the fix was
   verified. Reproduction is a warning, not a block — some incidents cannot be
   reproduced, and pretending otherwise would make the gate lie.
4. CI job `gate` builds two capsules offline (`e2e/capsule_fixture.py`), requires
   the verified one to pass and the unverified one to be blocked — the gate is
   tested, not assumed.

## P7 — metrics and console (done)

1. `metrics.py` produces the evidence pod state cannot carry, in one shape from
   two sources: `prometheus` (PromQL over `CM_PROMETHEUS_URL`, a five-minute
   window of `http_requests_total` / `http_request_duration_seconds` /
   `container_memory_working_set_bytes`) and `probe` (a bounded replay of 20
   `POST /charge` requests through the same `service_url` tunnel stages 6 and 8
   use, so before and after are one measurement). `CM_METRICS_SOURCE` =
   `auto` | `prometheus` | `probe` | `none`.
2. The probe is skipped when the pods are not Ready — a replay against a
   CrashLooping pod describes the rollout, not the code — and when no source can
   measure, the reading is `source=unavailable` with `error_rate=null`. The
   `code_regression` rule reads 0 from that, which is correct: a hole in the
   evidence must not become a hypothesis.
3. The reading is written as `metrics/error_rate.json`, `p95_latency.json`,
   `restarts.json`, `memory_working_set.json` and the raw `reading.json`, and
   summarised in `capsule.json#metrics`. The report, the console and the
   correlator all read the same numbers; `correlate_capsule` re-derives the
   hypotheses offline from the capsule alone.
4. Stage 8 is now honest for traffic faults: `remediation.traffic_verdict`
   requires `error_rate <= 0.2` re-measured after the action, and refuses to
   certify when no measurement was possible. The measurement is sealed as
   `verify/metrics.json`.
5. The console is one static file served at `/` (`/api` keeps the JSON index):
   searchable incident list, verdict card with confidence, pipeline track beside
   the ranked hypotheses and their evidence refs, deployments against the change
   set, live traffic, reproduction, remediation and evidence integrity, plus
   Evidence / Report / Capsule tabs (the last renders `capsule.json`, the report
   tab renders `report.md`). Incidents have their own URL (`#/incidents/<id>`).
   No framework, no CDN, no build step — it has to work in a closed cluster.
6. `deploy/monitoring/` carries the `PrometheusRule` set for the five scenarios
   (with the `service`/`namespace` labels the webhook reads) and a Grafana
   dashboard for the demo workload. `payments-api` now exports `/metrics` so the
   Prometheus path has real series; Minikube runs the probe path instead.

## P8 — evaluation (done)

`scripts/evaluate.py` runs one scenario per loop from a healthy release: deploy
the fault through `ci-deploy.sh` (so the ledger sees it), wait until the fault is
visible in the cluster, fire the Alertmanager payload the PrometheusRule would
have raised, then drive investigate → reproduce → remediate → apply → gate and
record every stage. `docs/evaluation.md` is the result of run `p8-d`:

| | S1 | S2 | S3 | S4 | S5 |
|---|---|---|---|---|---|
| class (confidence) | image_pull 0.92 | crash_loop 0.74 | oom_killed 0.91 | readiness_failure 0.71 | code_regression 0.78 |
| reproduced | confirmed | confirmed | confirmed | confirmed | confirmed |
| policy | auto | approve | approve | approve | approve |
| verified + gate | pass / open | pass / open | pass / open | pass / open | pass / open |

Two fixes came out of the run: `relevant_events` (a namespace's event history
belongs to every earlier incident, so evidence cited pods that no longer existed
and the same `Failed` line three times), and a compact `capsule.json#remediation`
summary so the console, the API and a reviewer read the decision and the verdict
without opening `remediation.json`.

## P9 — projects (done)

A project is one service in one namespace: `projects.py` holds the registry,
`routers/projects.py` the CRUD and `GET /projects/{id}/check`, and the ledger,
incidents, collection, reproduction, remediation and policy lookups all take a
`project_id`. Projects arrive three ways — explicit `POST /projects`, a deploy
for an unregistered pair, or an alert for one — and `investigate` heals a missing
registration before stage 2 so no incident ever runs under another project's
ledger or allowlist.

Two decisions worth recording:

- **No invented probe.** A project registered by an event starts with
  `probe_json=""`; stage 2 then records traffic as `unavailable`, and stage 6
  blocks a `code_regression` with "no probe configured … cannot be reproduced
  without one" instead of replaying an endpoint that is not being served. The
  demo probe (`POST /charge`) is only used for the project bootstrapped from
  `CM_WATCHED_SERVICE`/`CM_WATCHED_NAMESPACE`. Either shortcut would turn a 404
  from our own probe into a confirmed regression.
- **Policies are copied, not referenced.** A new project gets a copy of
  `deploy/policies.yaml` with `allowed_namespaces: [<its namespace>]`, so adding
  a project cannot widen another project's guardrails.

Observed on `minikube -p changemedic` (one install, two workloads, 2026-11-16):

| Check | Result |
|---|---|
| `pytest services` | 172 passed (23 in `test_projects.py`, 5 in `test_replay.py`) |
| default project seeded at startup | `payments-api-demo`, `POST /charge`, `allowed_namespaces: [demo]` |
| second workload deployed in `orders` | `ci-deploy.sh --release orders-api` → project `orders-api-orders` auto-registered, `probe=null`, `last_good_revision=2` |
| probe added to the second project | `PATCH /projects/orders-api-orders` → `POST /charge × 20 (error ≥ 400)`; `check` then passes 7/7 in the console ("all wired") |
| S5 code regression on the second project | alert → `code_regression 0.78` from its **own** probe (20/20 errors, p95 51 ms), 15-artefact capsule, `reproduced in cm-repro-…` |
| approval + action | `remediate` → `awaiting_approval` (policy `approve`), `apply` → `helm rollback orders-api -> revision 3` |
| verification | stage 8: "pods Ready and 0% of 20 replayed request(s) fail (probe measurement)", incident `resolved`, `verified=true` |
| gate | `./scripts/gate.sh /tmp/cmdev3/capsules/inc-…` → 5/5 PASS, `gate: open` |
| scoping | demo project's incident list stayed empty throughout; `?project=` filter returns only that project's rows; ledger `last_good_revision` differs per project (2 vs 3) |
| console | project picker, project page (wiring, 7 checks, policy table, `policies.yaml`), project-scoped incident list, `#/projects/<slug>` and `#/projects/<slug>/incidents/<id>` deep links; no console errors |
| load-bearing API guards | duplicate explicit slug → 409, `probe.path` without `/` → 422, delete with incidents → 409 |

Two fixes came out of building it: the Kubernetes client's credentials are
process-global, so `changemedic/kube.py` now builds a private `ApiClient` per
project (two projects on two clusters would otherwise race between
`load_kube_config()` and the first call); and the chart's operator `Role` is now
rendered once per namespace in `guard.allowedNamespaces`, because a second
project in another namespace was collecting into a 403.

## Remaining work

1. ~~Demo script~~ — `docs/demo.md`.
2. ~~Capsule archive~~ — `GET /incidents/{id}/capsule.tar.gz`, verified by
   downloading, unpacking and running `sha256sum -c manifest.sha256`.
3. **EKS smoke test — not done, and it is the one claim in the README that is
   documented rather than demonstrated.** `deploy/eks/cluster.yaml` describes the
   topology and `install.sh --storage-class gp3` is the install, but no EKS
   cluster was created for this project: the AWS identity available here is
   denied `eks:ListClusters` (and `eksctl` is not installed), and the disk that
   holds the container runtime is at 96%, so a second local distribution could
   not be stood up either. Everything measured in `docs/evaluation.md` comes from
   Minikube 1.35.1. The charts contain nothing Minikube-specific (`helm lint` and
   `helm template` run on every push), but "runs on EKS" is an argument, not a
   result.

## Environment notes

- Cluster: `minikube -p changemedic` (6 GB / 4 CPU limits), context `changemedic`.
  The node still reports the host's 16 CPU / 15 GiB capacity: Docker limits are
  cgroup limits, not visible capacity, so read `--cpus/--memory` from the start
  command rather than from `kubectl get node`.
- If `minikube start` fails with `RWLayer … is unexpectedly nil`, the container
  runtime's layer for the old node is corrupt. `minikube delete -p changemedic`
  (or `docker rm -f changemedic`) then start again; the images stay in the local
  daemon, so only the node is rebuilt.
- `docker build` can fail with `lease … not found` after that kind of restart;
  `docker builder prune -af` and re-run `scripts/build-images.sh`.
- Repo venv: `.venv` (Python 3.12 via uv). `/usr/bin/python3` is 3.14 — do not
  use it for pydantic 2.10.
- Images are built locally, `docker save`d to a tar and imported into the node by
  `scripts/build-images.sh`; CI pushes the same tags to GHCR.
- Local API for manual testing:
  `CM_DATA_DIR=/tmp/cmdev2 CM_DATABASE_URL=sqlite:////tmp/cmdev2/cm.db CM_MODE=assist .venv/bin/uvicorn changemedic.main:app --app-dir services/changemedic-api --port 8080`
- Local data: `data/` is gitignored; capsules land in `data/capsules/`.
