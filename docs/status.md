# Status / resume note

Last updated: 2026-11-18

## Where the project is

**P0 skeleton**, **P1 ledger + webhooks**, **P2 collectors + capsule** and
**P3 correlator**, **P4 reproduction**, **P5 remediation + verification**, **P6
report + promotion gate**, **P7 metrics + console**, **P8 evaluation**, **P9
projects**, **P10 developer onboarding**, **P11 production surface**, **P12
the monitoring stack**, **P13 scoped dashboards in the console** and **P14
the production install on EC2** are done and verified on a live cluster. Everything below was observed, not assumed;
`docs/evaluation.md` holds the five-scenario run.

## Verified working

| Check | Result |
|---|---|
| `pytest services` | 246 passed (SQLite) and 246 passed (Postgres 16, CI service container) |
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
   are documented as creating a field-manager entry. A helm *failure* takes the
   same fallback path: the plan carries the last-good manifest, and stage 8
   judges the result, so the tool's permission problem never becomes the
   incident's outcome. Helm's own error is kept in the detail.
4. The action is recorded in the ledger, and the deployment it replaced is marked
   `failed` — otherwise the generic "previous release was healthy" rule would
   make a known-broken revision the next rollback target. A rollback performed by
   hand (`scripts/heal.sh`) takes the same path: it reports itself with
   `status: restored`, which retires the broken row and records the restored
   revision as last-good, because it never went through the control plane.
5. Stage 8 polls the fault signature *and* replays the project's probe — pods
   Ready with 500s is not "fixed". Only then does it set `verified=true`; the
   result is written to `remediation.json`, `capsule.json#verification`, and the
   capsule is re-sealed.

Remaining gap: `auto_revert_on_failed_verification` is parsed but not acted on —
a failed verification leaves the incident `resolved: false` and waits for a
human, which is the conservative half of that policy but not all of it.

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
| `pytest services` | 173 passed (23 in `test_projects.py`, 5 in `test_replay.py`) |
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

### In-cluster run — where the host run was lying

Every result above came from `uvicorn` on the host, authenticating with the
operator's kubeconfig. The artifact that ships is the chart, whose pod uses its
own ServiceAccount. Running the same S5 through `./scripts/install.sh
--extra-namespace orders` (two projects, two namespaces, in-cluster credentials)
found a defect the host run could not see:

```
Error: update: failed to update: secrets "sh.helm.release.v1.orders-api.v7"
  is forbidden: User "system:serviceaccount:changemedic:changemedic"
  cannot update resource "secrets"
```

`helm rollback` stores the new release in a Secret **in the workload's
namespace**, and the operator `Role` granted `get/list/watch` on secrets. So the
rollback died after the target revision had already been computed: stage 7
`failed`, the incident sat in `awaiting_approval`, and nothing in the host-based
demo could ever have caught it — host auth is cluster-admin.

Three changes, then the same incident was re-run:

| Change | Why |
|---|---|
| operator `Role` gains `create/update/patch` on `secrets` | the helm release record is a Secret; same blast radius as the `patch` on `deployments` the Role already grants (that token can run arbitrary code as the workload) |
| `KubeExecutor.apply` falls back to the last-good manifest when helm fails | helm can be broken, version-mismatched, or under-permissioned; the plan already carries the manifest, and stage 8 decides what "fixed" means, so an error in the tool must not be recorded as an error in the world |
| `_helm_error()` strips helm's `WARNING:` lines before recording stderr | the 400-character stage detail was entirely kubeconfig warnings, i.e. an incident page that showed a failed rollback without saying why |
| `docker-entrypoint.sh` writes the kubeconfig with `umask 077` | it carries the ServiceAccount token, and helm is right to complain |

Re-run of `inc-20261117-035237-cd47` (project `orders-api-orders`, in-cluster):

| Stage | Observed |
|---|---|
| 2 collect | 1 pod, 7 events, 0 restarts; probe posted 20 requests to `http://orders-api.orders.svc.cluster.local/charge` from inside the pod — no port-forward, so no `pods/portforward` grant needed |
| 4 hypothesize | `code_regression` 0.78 |
| 6 reproduce | `cm-repro-20261117-035237-cd47` created, fault reproduced from the captured manifest |
| 7 remediate | `helm rollback orders-api -> revision 5`, `method=helm` |
| 8 verify | "pods Ready and 0% of 20 replayed request(s) fail (probe measurement)", `resolved`, `verified=true` |
| gate | capsule copied out of the pod's PVC, `./scripts/gate.sh` → 5/5 PASS, `gate: open` |

Then the fallback itself was exercised, by removing exactly one verb from the
live Role (`update` on `secrets`) and re-running a fresh S5 — the state a
misconfigured cluster would be in:

| Stage | Observed |
|---|---|
| 7 remediate | `rollback_release via api-apply: helm rollback failed: Error: update: failed to update: secrets "sh.helm.release.v1.orders-api.v11" is forbidden …` — the real cause, on the incident page |
| 7 applied | last-good manifest re-applied to `demo/orders`: Service replaced, Deployment replaced |
| 8 verify | "pods Ready and 0% of 20 replayed request(s) fail", `resolved`, `verified=true`, image back to `1.0.0` |
| gate | 5/5 PASS, `gate: open` |
| ledger | the row says `changemedic/api-apply`, next to the earlier `changemedic/helm` — which method ran is recorded, not assumed |

Attempting that run also found the *second* half of the same permission bug: the
manifest fallback replaces the Service as well as the Deployment, and the Role
granted `update` on `services` only to nobody — the first fallback died with
`403` on `replace_namespaced_service`. The Role now grants
`create/update/patch` on `services`, `configmaps` and `secrets`, and CI asserts
`("services", "update")` as well, because a permission that only one code path
needs still has to be tested from that path.

One operational note: patching a chart-managed object by hand (as the test above
did) makes the next `helm upgrade` fail with `conflict occurred while applying
object … Kind=Role: conflict with "kubectl-patch"`. Deleting the Role and
letting helm recreate it is the fix; the alternative is `helm upgrade --force`.

## P10 — developer onboarding (done)

A project was something an operator registered; a developer could not connect
their own repository, could not install what makes their deployment report, and
had to start an investigation to learn whether the service was up. P10 adds the
three surfaces that make onboarding self-service, per project:

- **`github.py` + `/projects/{slug}/github`** — a repository connection
  (`repo`, `branch`, `workflow`, token, HMAC secret). The token is write-only;
  `PUT` is tri-state (omitted keeps, `""` clears, a value replaces), because the
  console cannot send back a value it never received.
- **`POST /webhooks/github`** — HMAC-verified push receiver: record the head
  commit against the project, then `workflow_dispatch` the configured workflow
  if a token exists. The ledger still learns releases from
  `POST /webhooks/deploy`, so a commit is evidence, not a deploy.
- **`agent.py` + `/projects/{slug}/agent`** — one generated manifest per project:
  a `PrometheusRule` whose alerts are scoped by `app.kubernetes.io/name` and
  labelled `service`/`namespace`, plus a `ConfigMap` carrying the project's
  probe.
- **`/projects/{slug}/pulse` + console cards** — one bounded probe, cached 5 s
  in-process, polled by the console only while the project page is open; plus a
  three-step **Get set up** strip (repository, webhook, agent), a plain-language
  **Right now** reading and the commit list.

Two decisions worth recording:

- **A push does not write the ledger.** Recording it as a deployment would
  invent a release CI never reported, and then "what changed" would point at a
  commit instead of at the Helm revision that actually ran. The commit table is
  the missing half of the story, not a replacement for it.
- **No token is not an error.** A connection without a token records the commit
  and reports "no workflow was started" as a skip; the team's own CI still
  deploys. Only a configured dispatch that GitHub refuses becomes an error — and
  the commit stays recorded either way.

Observed while building it (2026-11-17, local API against `minikube -p
changemedic`):

| Check | Result |
|---|---|
| `pytest services` | 203 passed (30 new in `test_integrations.py`) |
| `ruff check .` | clean |
| repo normalisation | `https://github.com/acme/orders-api.git` stored as `acme/orders-api`; `.github/workflows/deploy.yml` stored as `deploy.yml` |
| token handling | `PUT` then `GET` → `has_token: true`, token absent from every response body; omitted token kept it, `""` cleared it |
| push, connected + secret | `POST /webhooks/github` with `X-Hub-Signature-256` → `received: ["payments-api-demo"]`, one commit row, subject line only |
| dispatch with a fake token | `dispatched: []`, `errors: ["… GitHub answered 401 …"]`, commit still recorded — the failure is per connection |
| wrong signature | `401`, no commit written |
| repo nobody connected | `200 {"ignored": …}` |
| pulse (in-cluster) | `replayed 20 request(s) against payments-api/demo (POST /charge × 20)`, `0%` errors, p95 48–57 ms across samples; second call inside 5 s served from cache |
| console | project page renders live pulse, onboarding checklist, GitHub card (form → summary → commits), agent card with 141-line manifest, copy/download; zero console errors; pulse timers cleared when navigating away |
| in-cluster | the `changemedic` pod was rebuilt and rolled out with this code: the new tables were created on the PVC database, `GET /projects/orders-api-orders/github` answered, a signed push from outside the pod recorded a commit, and the console at `:8081` showed pulse (20/20 requests, p95 10 ms), checklist 5/5 and the git commit; zero console errors |
| webhook URL honesty | in-cluster `externalUrl` is still `http://localhost:8080`, so the GitHub card warns that GitHub cannot deliver to it instead of presenting it as ready |

Two defects found by looking rather than by testing:

- The cards were built by `projectPage()` without ids, so the asynchronous
  refresh could never find them to replace — the page stayed on "Reading the
  connection…" after a successful fetch. Ids now belong to the builders.
- PyYAML folded long PromQL expressions into escaped quoted scalars, which made
  the generated manifest unreadable in review. They are emitted as `|` blocks
  now. Round-trip to the same expression is asserted by loading the manifest back.

### Console clarity pass (same day, after testing on the configured cluster)

The first version was correct and hard to read: five onboarding ticks that
repeated the cards below them, `ERROR RATE / P95` tiles, and a GitHub form whose
fields assumed you already knew what `workflow_dispatch` was. Reworked in
`static/index.html` only — still one file, no CDN, no build step:

- **Get set up** replaces the checklist with three numbered steps that carry the
  state of each (repository, webhook, agent) and jump to the card that does the
  work. Step 2 changes from "waiting for the first push" to "receiving pushes"
  when the API returns a commit.
- **Right now** replaces *Live pulse*: one sentence ("All 20 test requests
  succeeded"), then requests sent, failures and response time, with the probe and
  refresh interval in the footer. No percentage jargon; p95 is explained as "95%
  were faster".
- **Connect your repository** is step 1 of the flow, full width, with plain
  labels (`Deploy workflow`, `GitHub token`), an inline **Webhook · step 2** block
  (URL, copy, four GitHub instructions, signature state) and credentials under
  **Connection details** — the token still never comes back to the page.
- **Install the monitoring agent** is step 3: alert names as chips, the
  `kubectl apply` command, and the manifest behind a preview.
- Operator material (wiring, setup check, policy, `policies.yaml`) sits below an
  **Operator details** label, so the developer surface is the page's first
  screen.

Observed after the change:

| Check | Result |
|---|---|
| `pytest services` / `ruff check .` | 203 passed / clean |
| in-cluster (`:8081`, orders-api-orders) | new image rolled out; **Get set up** shows 1/2/3 with `not connected`, **Right now** one line + 20 requests, 0 failures, 28 ms; zero console errors |
| setup check from the console | **Run setup check** → 7 checks, `ok: true`, "ALL WIRED" chip |
| no-probe project (temporary fixture, deleted) | **Right now** says "No probe yet — there is nothing to measure." with an **Add a probe** button; step 3 says "6 alerts in one file" |
| narrow viewports | 880 px: steps stack, tiles 2-up; 430 px: single column, no overflow |
| cluster recovery | the Minikube node was OOM-killed during the final image build; it was rebuilt with the documented `minikube delete`/`start` path, the three images were reloaded, both charts reinstalled and both projects re-registered. The final `:8082` console shows the new cards with zero console errors |
| `scripts/install.sh --extra-namespace orders` | first run failed with "namespaces orders not found" — the chart renders a Role there before the namespace exists. Extra namespaces are now created up front; the rerun installed cleanly |

## P11 — production surface: access control, history and EC2 run (done)

What the previous phase lacked for a real handover: anyone reaching the console
could see everything, credentials were stored in clear text, commit history was
a five-row list, and there were no metrics for ChangeMedic itself.

- **Auth** (`auth.py`, `routers/auth.py`): password hashing, server-side
  sessions, HttpOnly cookie + CSRF, login rate limiting, invite-only signup,
  admin/client roles, project membership, disable flag, audit log. Off by
  default for a trusted install; the chart sets it on with a Secret.
- **Encryption** (`crypto.py`): GitHub token and webhook secret are Fernet
  encrypted at rest and decrypted only when calling GitHub.
- **Commit history**: `/projects/{slug}/commits` now links each push to ledger
  deployments with the same SHA and to incidents in the surrounding window;
  the console has a dedicated, searchable history view with branch filtering.
- **Telemetry**: `cm_*` metrics for HTTP, incidents, stages, remediations,
  webhooks, deploys and pulses; a `ServiceMonitor` option; admin and client
  Grafana dashboards; console link driven by `grafana.url`.
- **Chart**: `auth.*`, `grafana.url`, `monitoring.serviceMonitor.*`.

Observed on a low-cost EC2 host (not EKS), 2026-11-17:

| Check | Result |
|---|---|
| Host | `t3.large`, Ubuntu 24.04, ap-south-1, instance `i-00981e51966943b2e`, public IP `13.204.70.175`; k3s v1.37.2+k3s1 + kubectl installed from user data; single node Ready |
| Images | built on the instance (source copied as 160 KB tar) and imported into k3s containerd; no registry/ECR permissions needed |
| Install | `./scripts/install.sh --kubeconfig … --extra-namespace orders` → changemedic 1/1, payments-api 1/1, orders-api 1/1, PVC bound to `local-path` |
| Auth in cluster | Secret `changemedic-auth`, `auth.enabled=true`; `/auth/me` → `authenticated:false`, admin login → cookie + CSRF; console shows sign-in screen first |
| Console | after login: Get set up, Right now, GitHub, agent, admin **Access** card, operator cards; zero browser console errors |
| Live pulse | payments-api/demo: 20/20 requests, 0 failures, p95 46 ms |
| Commit history | signed-free push recorded, dedicated history view shows SHA/message/author/branch and linked deploy/incident badges |
| Cost note | one t3.large is far cheaper than an EKS control plane; EKS/ECR IAM calls remain denied for this AWS identity |
| demo app | public repo `its-sujeet/changemedic-demo-app` (FastAPI + Helm + deploy workflow + harness). Built on the instance, deployed as `checkout-api` in `demo`, onboarded as `checkout-api-demo` with probe and GitHub connection |
| real-world harness | healthy probe 200×20 → inject `failRate=1` → probe 500×20 → unique Alertmanager fingerprint → new incident `inc-20261117-163033-b4e3`, `code_regression` from live traffic, 8 stages, sealed capsule; report and archive URLs printed by `scripts/e2e.sh` |
| real GitHub push | ChangeMedic exposed on EC2 NodePort `30080` (`externalUrl=http://13.204.70.175:30080`), webhook installed in the demo repo with secret `s3cret`; push `78fafff` delivered `OK`, commit recorded with linked revision 4, `workflow_dispatch` started deploy workflow → success → deploy reported to the ledger |
| revert / rollback | approved remediation ran `helm rollback checkout-api -> revision 3`; stage 8 first failed because the chart's generated Service name did not match the project's `service` field. Added `fullnameOverride=checkout-api` to the demo chart, restored health; live pulse then read 20 requests / 0 errors, and a fresh alert created a new incident |
| control-plane metrics | `GET /metrics/` on the public endpoint showed `cm_http_requests_total`, `cm_incidents_total{project="checkout-api-demo",severity="critical",source="alertmanager"}`, `cm_deployments_total`, `cm_pulse_probes_total`, `cm_webhooks_total`, stage histograms and `process_resident_memory_bytes` |
| UI clarity pass | commit history now uses the same tag/detail card shape as Deployments (`latest` / `push`, release and incident badges); an unclassified incident says "cause not proven yet" with the next action, and deployment images render as short `name:tag` instead of full digests. Rebuilt/rolled out on EC2 and verified by browser screenshots |
| built-in real-time monitor | `monitor.py` probes every enabled project every 15 s, opens a deduplicated `monitor`-sourced incident at ≥20% errors over ≥10 requests and investigates it automatically. Chart values `monitor.*`; console chip **auto-monitor · every 15s**; banner under Right now. Fixed a UI bug where signing in through the form never started the health/monitor chip refresh |
| auto-monitor proof on EC2 | set `failRate=1`, sent **no** alert; 15 s later incident `inc-20261117-200313-9089` appeared with `trigger_source=monitor`, `code_regression`, sealed capsule and 8 stages. Restored `failRate=0`; pulse back to 20 requests / 0 errors |
| local end-to-end run (minikube v1.35) | fresh cluster, images built and loaded, `install.sh` + auth + monitor + demo controls. Full chain executed: `failRate=1` + `image.tag=1.1.0` → ledger rev 4 → auto-monitor incident `inc-20261118-060144-dece` (`code_regression`, 0.78) → stage 6 `code_regression reproduced in cm-repro-…` → approved `helm rollback` → stage 8 `0% of 20 replayed requests fail; 2/2 regression checks passed`, incident `resolved`, `verified=true` |
| bugs found by that run | (1) `sanitize_for_serialization` drops `kind`/`apiVersion`, so a captured manifest re-applied nothing and stage 6 waited 90 s then blamed the code — fixed in `capture.manifest_yaml`, plus a plan-time refusal when a manifest yields no workloads. (2) A probe/check body written as a JSON string was sent as a JSON *string* (`422 Input should be a valid dictionary`) — both `parse_probe` and the regression runner now coerce JSON-looking strings. (3) `plan_remediation` refused `rollback_release` when the last-good row had no captured manifest even though `helm rollback <rev>` does not need one — relaxed for that action. (4) Demo-control alerts/deploys bypassed `cm_incidents_total`/`cm_deployments_total` — now incremented. |
| regression suite (stage 8) | `regression.py`: every project can carry a list of HTTP checks; `KubeExecutor._finish` replays them after the fault is gone and fails the stage if any check fails — a rollback that breaks another endpoint is not "resolved". Console: `N regression checks` chip + `checks` field in *Probe & policies*. Empty suite is reported as "no regression checks configured", never as a pass |
| synopsis coverage | `docs/synopsis-coverage.md`: every synopsis objective and stack item mapped to code, evidence and an honest status, plus a 10-minute demonstration sequence |
| monitoring stack ready to install | `deploy/monitoring/stack-values.yaml` (7-day retention on `local-path`, namespace-wide ServiceMonitor discovery, Alertmanager webhook to `/webhooks/alertmanager`) — Prometheus/Grafana are one `helm upgrade --install` away on the next instance |
| demo controls | `routers/demo.py` (admin-only, `CM_DEMO_CONTROLS_ENABLED`): break/heal call the demo app's new `/control` endpoint, alert/push/deploy build the same payloads as the webhooks. Console card with 6 buttons; "Fire alert" clicked in the browser created `inc-20261117-203710-563b` with zero console errors. All actions audited |

## P12 — monitoring stack installed and proven (done, 2026-11-18)

The last row that read *code + docs* in `docs/synopsis-coverage.md` was
Prometheus/Grafana. Both are now installed on the cluster and every claim about
them is produced by a run, not by reading the manifests: `scripts/verify-monitoring.sh`
checks targets, loaded rules, series and every dashboard panel, and exits
non-zero if anything is missing.

| Check | Result |
|---|---|
| Install | `helm upgrade --install monitoring prometheus-community/kube-prometheus-stack -n monitoring -f deploy/monitoring/stack-values.yaml` — chart 93.4.0 / operator v0.95.2; on minikube the Prometheus PVC class is overridden to `standard` (the file targets k3s `local-path`) |
| Pods | operator, kube-state-metrics, node-exporter, Prometheus 2/2, Alertmanager 2/2, Grafana 3/3 Running; Prometheus PVC Bound (8Gi) |
| Scrape targets | `changemedic` (ServiceMonitor), `demo-workloads` and `demo-payments` (new `PodMonitor`s) all `up`; 362 `cm_*` series, 7 demo `http_requests_total` series, 3 cAdvisor series |
| Alert rules | 6 rules in `changemedic.workload` loaded, 0 unhealthy — `PodCrashLooping`, `PodOOMKilled`, `ImagePullFailing`, `ServiceHasNoEndpoints`, `HighErrorRate`, `DeploymentReplicasMismatch` |
| Alert → incident | `failRate=1` + `image.tag=1.1.0` → `HighErrorRate{service="checkout-api"}` firing in Alertmanager → webhook → incident `inc-20261118-073538-b00b`, `trigger_source=alertmanager`, `fault_class=code_regression` (0.78) |
| Prometheus-sourced evidence | capsule `metrics/reading.json`: `source: prometheus`, `error_rate: 0.8902`, `window_seconds: 300`, detail `PromQL over 5m against http://prometheus-operated.monitoring.svc:9090` |
| Full chain on the alert path | re-investigate (live manifest captured) → stage 6 `code_regression reproduced in cm-repro-20261118-073538-b00b` → approved `helm rollback checkout-api -> revision 1` → stage 8 `pods Ready and 0% error rate over the last 60s (prometheus measurement); 2/2 regression checks passed` → `resolved` |
| Grafana | both dashboards provisioned through the sidecar; `/api/ds/query` returns data for **10/10** client panels and **9/9** admin panels |
| Bugs found by the run | see the table below |

Bugs this run exposed, all fixed in the same commit:

| # | Symptom | Cause | Fix |
|---|---|---|---|
| 1 | Alertmanager CR never reconciled: `undefined receiver "null" used in route`, no StatefulSet | `alertmanager.config.receivers` replaces the chart's default list, but the chart's Watchdog route still points at a receiver named `null` | keep a literal `"null"` receiver and route everything else there, with a child route `service=~"checkout-api\|payments-api"` → `changemedic`. Cluster noise (etcd, Watchdog) no longer creates ChangeMedic incidents |
| 2 | `PrometheusRule` created, never evaluated | applied without `-n monitoring`, so it landed in `default`; and `ruleSelectorNilUsesHelmValues` defaults to `true`, which drops rules without `release=monitoring` | `ruleSelectorNilUsesHelmValues: false` + `ruleNamespaceSelector: {}` in `stack-values.yaml`; install docs apply the file with `-n monitoring` |
| 3 | Every dashboard panel: "Datasource ${DS_PROMETHEUS} was not found" | the datasource template variable had no `current` value, so Grafana never resolved it | `current: {text: Prometheus, value: prometheus}`, `hide: 2` |
| 4 | Demo workloads never scraped | they expose `/metrics` but nothing told Prometheus about them | `deploy/monitoring/demo-podmonitor.yaml` (two PodMonitors, `service` relabelled onto every series) |
| 5 | `HighErrorRate` blamed `payments-api` whatever actually broke | rule grouped `by (namespace)` and hard-coded `service: payments-api` | group `by (namespace, service)` and label `service: '{{ $labels.service }}'` from the PodMonitor relabel |
| 6 | Stage 8 failed every *correct* rollback (`84% of None replayed request(s) fail`) | verification read the same 5m Prometheus window that still contained the pre-fix minutes, and printed a request count Prometheus does not report | `verify_settle_seconds` (75) then `verify_window` (1m) so the reading covers post-fix traffic only; `traffic_verdict` says "error rate over the last 60s (prometheus measurement)" |
| 7 | After the fix, stage 8 reported "no error-rate series" on a healthy service | `rate(http_requests_total{status=~"5.."})` has **no series** when nothing fails, and the absent numerator was read as "unmeasurable" | the denominator (request rate) decides whether anything was measured; an absent 5xx numerator is `0.0` (`test_prometheus_with_traffic_and_no_failures_reads_as_a_zero_error_rate`) |


## P13 — dashboards in the console, scoped to the viewer (done, 2026-11-18)

Grafana is the operator's surface, and it stays that way. It is not the developer
surface: its variables are editable textboxes, so anyone who can open the client
dashboard can retype `$namespace` and read another project's series. The console
therefore does not embed or proxy Grafana. It asks ChangeMedic for the same
panels over the same PromQL, and the server builds each query from the project
row the signed-in actor is allowed to see — there is no parameter to widen.

| Check | Result |
|---|---|
| `GET /dashboards/projects/{slug}` | 10 panels (requests, error rate, latency, restarts, memory, replicas, plus incidents/deploys/pulses/remediations for that project); member of the project or admin |
| `GET /dashboards/control-plane` | 9 panels of ChangeMedic's own `cm_*` metrics (HTTP rate/p95/5xx by route, incidents, stage p95, remediations, webhooks, pulse, memory); `require_admin` |
| Scope comes from the database | `project_panels()` interpolates `namespace`, `service` and project id from the row; `_SAFE_NAME` refuses anything that is not a k8s name instead of escaping it |
| Live: admin | project dashboard 200 with 10/10 panels available, control plane 200 with 9/9 (17 routes, 8 latency series, 4 stages) |
| Live: invited client | own project 200 (10/10), control plane **403** (`admin role required`), another project **404**, anonymous **401** |
| Live: console | `#/dashboards` and `#/projects/<slug>/dashboard`, `d` shortcut; a client renders one section (their project), an admin renders two (project + *ChangeMedic control plane*); 15 s poll, zero console errors |
| Bounded queries | `window`/`step` come from the browser, so they are normalised: an unparseable value falls back to `1h`/`60s` and is echoed as what was drawn; a step that would exceed 2,400 points per series is widened (`window=24h&step=1s` → `36s`), so a signed-in tab cannot make Prometheus build 86,400 points × 19 panels |
| Tests | `tests/test_dashboards.py` — queries pinned to the row, client 404/403, admin-only, Prometheus unconfigured and unreachable, unsafe stored name, step widening, window fallback, window bounds |
| Re-runnable proof | `CM_API_URL=http://127.0.0.1:8083 ./scripts/verify-monitoring.sh` — logs in, checks 10/10 and 9/9, then invites a fresh client and asserts 200 / 403 / 404 |

The console remains one static file with no CDN and no build step; the panels are
plain SVG drawn from `/dashboards/...`, and an unreachable Prometheus is a panel
detail on the page, never a 500.

## P14 — production install on EC2 (done, 2026-11-18)

The account denies `eks:*`, `ecr:*`, `s3:*` and most `iam:*`, but EC2 is allowed:
`aws ec2 run-instances --dry-run` returned `DryRunOperation`, so the production
topology is **EC2 t3.large (2 vCPU, 8 GB, 40 GB encrypted gp3) + k3s v1.37.2**,
the cheap path the synopsis describes. Nothing was created on EKS.

| Check | Result |
|---|---|
| Instance | `i-0df53b6329b83db77`, `13.127.104.120` while running (Elastic IP released 2026-11-27; instance terminated 2026-11-28), Ubuntu 24.04, security group `sg-0df10276733972aae` (22/6443 from the operator IP, 80/443 public) |
| Cluster | k3s v1.37.2, Traefik ingress + local-path storage, remote `kubectl` over the public API |
| Images | built on the node, imported into containerd, `imagePullPolicy: Never` (GHCR/ECR need credentials this identity does not have) |
| Database | Postgres 16 StatefulSet on a 10Gi PVC; API uses `psycopg` with the URL from Secret `changemedic-db`; full suite passes against it, and CI runs it as a second job |
| TLS | cert-manager + Let's Encrypt, HTTP-01 through Traefik on `13-127-104-120.nip.io`; `Certificate/changemedic-tls` Ready, `curl https://.../healthz` 200 with verify result 0, issuer `CN=YR2` |
| Identity | auth on, generated password in Secret `changemedic-auth`, `externalUrl=https://...` so the cookie is Secure and invite links are https |
| Hardening | non-root 10001, no capabilities, read-only rootfs, RuntimeDefault seccomp, 30 s termination grace + 5 s preStop |
| Backups | nightly CronJob `pg_dump -Fc` to a separate 20Gi PVC, 14-day retention; a manual `backup-smoke` job completed and wrote `changemedic-20261118T133247Z.dump` (28.5K) |
| Monitoring | kube-prometheus-stack installed; 3/3 targets up, 6/6 rules loaded, 332 `cm_*` series, both Grafana dashboards 10/10 and 9/9 with data |
| Gate | `CM_PROM_URL` + `CM_API_URL` + admin password → `scripts/verify-monitoring.sh`: targets/rules/series/panels + admin 10/10 and 9/9, client 200 own project / 403 control plane / 401 anonymous — `monitoring verified` |
| Console | the production dashboard was opened in a browser over https: admin sees 10 project panels and 9 control-plane panels, 0 console errors |
| Full incident chain on production | injected S5 (`image.tag=1.1.0`) → `HighErrorRate` fired → Alertmanager webhook → `inc-20261118-134917-fdf7` (`code_regression`, 0.78, `trigger_source=alertmanager`) → 8-stage capsule (16 artefacts, integrity ok) → `code_regression reproduced in cm-repro-20261118-134917-fdf7` → approved `helm rollback checkout-api -> revision 1` → `pods Ready and 0% error rate over the last 60s (prometheus measurement)` → `resolved`, `verified=true`; the demo workload is healthy again |
| CI | 8 jobs green, including `unit tests on Postgres` against a Postgres 16 service container |
| Grafana | exposed on its own https hostname `https://grafana-13-127-104-120.nip.io` with a second Let's Encrypt certificate; `/api/health` 200 with verify=0 and both provisioned dashboards readable. The pod runs in `monitoring` like the rest of the stack — the old port-forward was only a way to reach its in-cluster Service |
| Stop / restart | instance stopped and started again; the released public IP was replaced with Elastic IP `13.127.104.120` (`eipalloc-0b011958f02c67274`, released 2026-11-27; instance terminated 2026-11-28), the k3s API SAN and the ingress host were updated, a new Let's Encrypt certificate was issued for the new name, and all data (Postgres, projects, incidents, capsule) survived the restart |

The harness needed two production-specific fixes, both now in the gate: the
session cookie is `Secure` so a local HTTP port-forward needs a cookie policy
that accepts it, and Helm's `--wait` blocks on a `WaitForFirstConsumer` backup
PVC that no pod mounts until the CronJob runs — the installer waits for the
Deployment rollout instead.

## P15 — observability agents, log detection and AI groundwork (done except Shirudo gating, 2026-11-26)

| Check | Result |
|---|---|
| Alloy | `grafana/alloy` DaemonSet in `observability`, tails `/var/log/pods` with namespace/pod/container relabelled from the log path, ships to Loki; pod Running |
| Loki | `grafana/loki` 3.6 single binary on a 10Gi PVC, 7-day retention; `count_over_time({job="kubernetes-pods"}[5m])` = 18,993 lines across 99 streams; Loki datasource added to Grafana |
| Log watcher | `CM_LOGWATCH_ENABLED=true` queries Loki for panic / traceback / 500 bursts scoped from the project row; a synthetic 12-line burst opened `inc-20261126-172749-645c` (`trigger_source=logwatch`, `panic burst ... (12 in 2m)`) and a second burst opened `inc-20261126-174027-9564`, with stages 2–5 complete |
| Bug found by the live run | `logwatch_loop` passed a synchronous `investigate_incident()` call to `create_task()`, which raised `TypeError: a coroutine was expected`; fixed with `asyncio.to_thread`, verified by the second incident completing collect/correlate/capsule |
| AI reviewer | `ai.py` + `AiReview` table + admin POST / GET endpoints; structured output validated, input hash cached, provider interface (fixed/OpenAI-compatible). Advisory only: no fault-class change, no remediation, no cluster writes. 257 tests pass |
| Patch authoring | `patch.py` + `scripts/ai-patch.py`: path-escape-safe unified diff, `git apply --check`, test run in a sandbox with `--buggy` overlay. The S5 fixture proposal reached `status=ready` with `7 passed` and `diff_sha256=39f8052c…`; nothing was deployed |
| Shirudo | eBPF signed-upatch platform, BSD-2. Prerequisite checker written; **not installed**: stock EC2 kernel lacks the signed-loader ABI and there is no TPM 2.0. Production remediation stays Helm rollback until a patched target exists |
| Fast redeploy | `scripts/redeploy-fast.sh` added: one command creates/starts a fresh instance, fixes clock skew, opens SSH/API for the current IP, installs k3s, builds and imports both images, installs monitoring+Alloy+Loki, installs the AI bridge on the node, creates Secrets, installs ChangeMedic with TLS, and smoke-tests both hostnames. Re-running it is idempotent |
| EC2 AI integration | bridge installed on the current instance (public `65.2.139.56`, private `172.31.28.118`) via `deploy/ai/install-bridge.sh`; it runs as root because the gateway writes its catalog files beside the config, and a debug foreground process initially held port 10181 — after killing it the systemd service is `active` and serves `/v1/models` (10 models). `CM_AI_URL=http://172.31.28.118:10181/v1` from the pod, key from Secret `ai-key`; `POST /incidents/inc-20261128-092719-f705/ai-review` returned 200 in 5.1 s with `model=hy4-flash-free`, and GET returned the stored review |
| AI robustness | free-tier models returned partial JSON, unfamiliar labels (`insufficient_context`) and 429s. `HTTPProvider` now retries with an explicit field reminder, backs off and rotates `CM_AI_FALLBACK_MODELS` on 429, and `validate()` maps unfamiliar advisory labels to `unknown` while still requiring a real summary and at least one next check. 259 tests pass |
| Final EC2 proof | after those fixes, `POST /incidents/inc-20261128-094038-4ec0/ai-review` on the public API returned **HTTP 200 in 6.4 s** with `model=beam-free`, `fault_class=unknown`, `confidence=0.1`, a full summary and next checks. Earlier successful reviews used `hy4-flash-free` (4.3 s locally, 5.1 s on EC2) |
| AI bridge on the node | `deploy/ai/install-bridge.sh` installs the checksum-pinned v1.5.1 `opencode2api` release as a systemd service on EC2, listening on `0.0.0.0:10181` inside the node (port not open in the SG). The exact config template was started locally and returned 10 free models plus `PONG` from `hy4-flash-free`; no SSH tunnel is used |
| Local AI bridge | found `/usr/local/bin/opencode2api` on this workstation: an OpenAI-compatible endpoint at `http://127.0.0.1:10181/v1`, local key `public`, 10 free models. `hy4-flash-free` answered a real chat completion in ~1 s; several other free models were rate-limited. Wired ChangeMedic's `HTTPProvider` to it via `CM_AI_URL`/`CM_AI_KEY`/`CM_AI_MODEL` and called `POST /incidents/inc-20261128-090256-fb44/ai-review`: **HTTP 200 in 4.3 s** with a validated JSON review (`fault_class=unknown`, `confidence=0.1`, 4 next checks, `model=hy4-flash-free`). `GET` returned the stored review; a second POST got a new hash because the capsule stages had changed in between — the cache is keyed on the exact evidence, as designed |
| Console proof | opened an incident over https in the browser: the capsule tab renders both `capsule.json` and *AI review (advisory)* with a Run button for an admin, 0 uncaught errors (503 from an unconfigured model is displayed inline) |
| Operator lesson | rebuilding an image under the same tag does **not** change the Deployment template, so `helm upgrade` did not restart the pod and the console still served the old asset; `kubectl rollout restart deploy/changemedic` was required after `ctr images import` |
| Gate after the changes | `scripts/verify-monitoring.sh` still reports `monitoring verified` with 3/3 targets, 6/6 rules, both Grafana dashboards and the scoped console dashboards |
| Console | the incident's capsule tab now carries an *AI review (advisory)* card: GET shows a stored review, an admin can request one; the rule engine remains the authority on `fault_class` |
| Deploy reporting | `report-deploy.sh` now posts from a file and prints the server body on failure — a large manifest previously produced an empty pipe into `json.tool` and hid the real error |

## P16 — Phase 5/6 implemented and proven on a fresh instance (2026-11-28)

| Check | Result |
|---|---|
| Fresh deploy | `scripts/redeploy-fast.sh --create` created `i-0e44fbb32a2c4d8da` (public `3.110.149.90`, private `172.31.29.245`) and deployed k3s, both images, Postgres, monitoring, Alloy/Loki, the AI bridge, Secrets, ChangeMedic and both TLS hostnames from one command. Four fixes were found and made in the script: TLS SAN insertion on a fresh unit, `sudo docker`, the bridge working directory, and a second `checkout-api` release so the `demo-workloads` target exists |
| Gate | `scripts/verify-monitoring.sh` → `monitoring verified` on the fresh node |
| Baselines | `changemedic/baseline.py` compares last hour to the previous hour for requests, error rate, p95 and restarts; `GET /dashboards/baselines` and an admin *Baseline deviations* card show observations only — no incident is opened |
| Protect | `changemedic/protect.py` + `GET /dashboards/protect` and an admin *Protect* card show Shirudo upatch state, attestation age and unsigned-loader attempts from Loki. Read-only: ChangeMedic never signs or loads a upatch |
| Log-signature correlation | `logsig.py` reads fixed Loki signatures into `capsule/logs/signatures.json`; the correlator adds a second `code_regression` hypothesis when a new signature follows a ledger diff. Live: `inc-20261128-105353-cf6a` ranked `code_regression (0.78)` from 4 changed fields plus the log hypothesis |
| Stage 8 log regression | A project check with `log_absent` queries Loki; the window is 30 s so it fits inside the 75 s settle. The same-instance S5 run first failed stage 8 with `RuntimeError: Loki is not configured` (getter not threaded through), then passed after the getter defaulted to `CM_LOKI_URL` |
| Full all-layers run | healthy ledger row → `ci-deploy.sh` S5 (`image.tag=1.0.0 → 1.1.0`) → traffic → `logwatch` incident `inc-20261128-105353-cf6a` (`server_error burst`, 40 lines in 2m) + `HighErrorRate` firing → correlate `code_regression 0.78` → capsule 17 artefacts → `code_regression reproduced in cm-repro-20261128-105353-cf6a` → approved `helm rollback checkout-api -> revision 1` → `pods Ready and 0% error rate over the last 60s (prometheus measurement); 4/4 regression checks passed` → `resolved`, `verified=true` |
| hy4 model selection | production values now pin `model: hy4-flash-free` with fallbacks `beam-free,big-pickle` and `maxInputChars: 6000`; `redeploy-fast.sh` passes the same flags. After a stop/start the new IP `43.205.107.5` got a fresh k3s SAN and new certs, and `POST /incidents/inc-20261128-113910-5b61/ai-review` returned **HTTP 200 in 7.1 s** with `model=hy4-flash-free`, a validated summary, `fault_class=unknown`, `confidence=0.1` and 4 next checks |
| AI on this run | advisory review was attempted but free-tier models returned invalid/partial JSON; earlier runs on the prior instance returned valid reviews in 3–6 s. The AI path remains advisory and cannot change this outcome |
| CI | a new `observability + ai manifests` job renders the AI-enabled chart and checks the shell scripts; 271 tests pass |

## P17 — high availability (done, 2026-11-28)

| Check | Result |
|---|---|
| Shirudo state mount | chart `shirudo.statePath` mounts an operator-written attestation JSON read-only into the API; `Protect` reads it. Helm lint and template pass with and without the mount |
| Shared locks | `worker_lease.py` uses one `worker_leases` row per job with an atomic `INSERT ... ON CONFLICT ... DO UPDATE WHERE expired` statement that works on both SQLite and Postgres; `monitor`, `logwatch`, `reproduction` and `remediation` now take leases instead of `threading.Lock`. Four unit tests cover exclusivity, release, expiry takeover and independent jobs |
| Rollout | chart `replicaCount: 2`, `RollingUpdate` (`maxUnavailable=0`) and a `PodDisruptionBudget` with `minAvailable: 1`; a SQLite single-node demo must override replicas to 1 |
| Live proof | on instance `i-0e44fbb32a2c4d8da` the helm upgrade rolled out two `1/1 Running` API pods, the PDB allows 1 disruption, and `worker_leases` held exactly one holder for `monitor` and one for `logwatch` — both replicas started, but only one of each singleton job can run |

## P18 — alerts and notifications in the console (2026-11-28)

| Check | Result |
|---|---|
| Alert endpoint | `GET /dashboards/alerts` reads Prometheus `/api/v1/alerts`, maps each alert to a project by `project` label or by `service`/`namespace`, and filters by `auth.visible_project_ids`. An outage is `available=false` with a detail, never a 500 |
| Notification endpoint | `GET /dashboards/notifications` derives recent events from incidents and their `remediate`/`verify` stage rows, so the bell cannot disagree with the incident timeline. Scoped to visible projects |
| Console | topbar bell with a count badge, `n` shortcut and a drawer with *active alerts* and *recent notifications*; an *Active alerts* card on the dashboards page; clicking a notification opens its incident |
| Live proof | admin: badge `4`, drawer with 4 firing alerts and 7 notifications, 0 uncaught errors; client invited to `payments-api-demo`: alert counts `{firing: 0, pending: 0}` (cluster-level alerts with no project are hidden) and notifications only for `payments-api-demo` |
| Tests | four new tests cover admin/client alert visibility, outage handling and notification scoping; 275 tests pass |

## P19 — AI agent with developer-owned permissions (2026-11-29)

| Check | Result |
|---|---|
| Agent | `ai_agent.py` reads the incident evidence, asks the configured model for `action/reason/risk/confidence/patch`, then applies the project's permissions before doing anything |
| Developer controls | `GET/PATCH /projects/{slug}/ai-policy` lets a project member set `enabled`, `autonomy` (`off/suggest/approve/auto`), `allowed_actions`, `allowed_namespaces` and `max_risk`. Every change is audited. |
| Safe execution | Only the tested remediation path can run automatically (`remediate_incident(approved=True)`); patch output stays a proposal. Blocked decisions are logged with the reason. |
| Logs | `GET /incidents/{id}/ai-log` returns every decision with status, action, reason, model and timestamp; the console renders the permissions form and the log in the capsule tab. |
| UI animation | Re-investigate now animates stages 2–5 with a pulse while the API polls; resolved/verified cases keep their diagnosis and the button is disabled so a re-run against a healthy cluster cannot erase the proven cause. |
| Tests | `test_ai_agent.py` covers defaults, project policy writes, blocked actions and the log endpoint; 284 tests pass. |

## P20 — Dashboard-level AI trigger, Loki logs, and scoped incident lists (2026-11-30)

| Check | Result |
|---|---|
| AI card on the dashboard | `aiAgentCard()` now renders on the project dashboard and on incident overview, not only in the capsule tab. It exposes the permissions form, **Run agent on latest incident** / **Run agent on this incident**, the decision log, and a **Last AI run** panel that appears immediately after a click. |
| Immediate feedback | `runAgent()` disables the button, shows `Running AI agent…`, writes `state.aiAgent.last`, and re-renders. A no-incident case writes a visible `blocked` result instead of failing silently. |
| Loki card on the dashboard | `logCard(project.id)` renders the last 30 minutes of Loki lines for the selected project via `GET /dashboards/projects/{slug}/logs`. Live: 20 log lines rendered on the client dashboard. |
| Live AI run as client | Logged in as `showcase-checkout@example.com`, clicking **Run agent on latest incident** produced action id 10: `proposed · review · fallback-rules`, incident `inc-20261129-190006-da8a`, and **Last AI run · 9s ago** appeared in the card. |
| Scoping bug found and fixed | `list_incidents()` applied `.limit(limit)` *before* filtering by `visible_project_ids`. A client invited only to `checkout-api-demo` saw `[]` for `/incidents?limit=1` because the newest row belonged to `payments-api-changemedic`, so the dashboard had no incident to run the agent on. The query now filters by visibility first, then orders and limits. |
| Live proof of the fix | As the client, `GET /incidents?limit=1` → `inc-20261129-190006-da8a checkout-api-demo resolved`; as admin the same call → `inc-20261129-202051-f5ba payments-api-changemedic`. Regression test `test_client_list_scopes_before_limit` in `test_auth.py` pins this. |
| Verification | 289 tests pass, ruff clean, CI green; image rebuilt on EC2 and imported into k3s, `changemedic` deployment rolled out. |

## Remaining work

1. ~~Demo script~~ — `docs/demo.md`.
2. ~~Capsule archive~~ — `GET /incidents/{id}/capsule.tar.gz`, verified by
   downloading, unpacking and running `sha256sum -c manifest.sha256`.
3. **EKS smoke test — not done; the account denies `eks:ListClusters` and
   `ecr:DescribeRepositories`, so production runs on EC2 + k3s as designed.** `deploy/eks/cluster.yaml` describes the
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
