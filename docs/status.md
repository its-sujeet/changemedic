# Status / resume note

Last updated: 2026-10-31 01:52 IST

## Where the project is

**P0 skeleton**, **P1 ledger + webhooks**, **P2 collectors + capsule** and
**P3 correlator + change set** are done and verified on a live Minikube
cluster. Everything below was observed, not assumed.

## Verified working

| Check | Result |
|---|---|
| `pytest services` | 60 passed |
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
| 2 collect | pods, events, deployments, logs (`--previous` + current) | `pipeline.default_collector` |
| 3 correlate | diffs rendered values, last-good vs current revision | `changeset.build_change_set` |
| 4 hypothesize | 5 fault-class rules, ranked, each with capsule refs | `correlate.correlate` |
| 5 capsule | writes `data/capsules/<id>/` + `manifest.sha256`, verifies | `collectors/capsule.py` |
| 6 reproduce | **not implemented** (`/incidents/{id}/reproduce` → 501) | — |
| 7 remediate | policy engine + autonomy ladder done, actions pending | `policies.py` |
| 8 verify | **not implemented** | — |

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
6. **`helm get values` ≠ `helm get values --all`.** The first returns user
   overrides only, the second the whole effective document. Mixing them across
   two ledger rows produced a 38-field "change set" of chart defaults. Always
   `--all`; the change set additionally separates `edited` from `added`.
7. **The ledger's revision must be the Helm revision** (`helm status -o json`
   `.version`), not the Deployment's `deployment.kubernetes.io/revision`
   annotation. They diverge as soon as a release is rolled back.
8. **SQLite files are fragile across restarts.** Killing a uvicorn that holds
   `cm.db` and deleting the file underneath leaves the old process writing to a
   deleted inode; the replacement then fails to bind `:8080` and you debug the
   wrong process. Kill the listener, then start.

## Next step: P4 — reproduction runner

Goal: prove the hypothesis by re-creating the failing revision in an isolated
namespace and replaying traffic against it, without touching `demo`.

1. `services/changemedic-api/changemedic/reproduce.py`
   - `create_namespace(cm-repro-<short-id>)` with `ResourceQuota` (cpu 1, mem
     512Mi, 4 pods), `LimitRange`, default-deny `NetworkPolicy`, label
     `changemedic.io/repro=true` + `expires-at=<now+30m>`
   - install the incident's failing revision as its own Helm release from the
     ledger's captured values (`deployment_values`), not from the live cluster
   - wait for the expected failure signature with a deadline, asserting the
     *same* fault class the correlator claimed
   - replay through the in-namespace service (reuse `e2e/replay.py` logic) for
     `code_regression`
   - always tear down; record the outcome in stage 6 and in
     `capsule.json#reproduction`
2. `POST /incidents/{id}/reproduce` → 202 + background task; stage 6 status and
   detail carry `confirmed` / `not_reproduced` / `error`.
3. Guard: refuse to reproduce without `last_good` + captured values, and refuse
   when the reproduction namespace budget is exhausted.
4. Tests: pure-function reproduction planner + a fake runner; no cluster needed
   for CI.

Then **P5**: remediation through the policy ladder (`auto` executes rollback,
`assist` proposes and waits for `POST /incidents/{id}/apply`), and stage 8
re-runs the replay to prove the fix.

## Environment notes

- Cluster: `minikube -p changemedic` (6 GB / 4 CPU), context `changemedic`.
- Repo venv: `.venv` (Python 3.12 via uv). `/usr/bin/python3` is 3.14 — do not
  use it for pydantic 2.10.
- Images built locally and loaded with `minikube image load`; CI pushes the same
  tags to GHCR.
- Local API for manual testing:
  `CM_DATA_DIR=/tmp/cmdev2 CM_DATABASE_URL=sqlite:////tmp/cmdev2/cm.db CM_MODE=assist .venv/bin/uvicorn changemedic.main:app --app-dir services/changemedic-api --port 8080`
- Local data: `data/` is gitignored; capsules land in `data/capsules/`.
