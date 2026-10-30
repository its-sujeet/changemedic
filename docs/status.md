# Status / resume note

Last updated: 2026-10-31 01:52 IST

## Where the project is

**P0 skeleton**, **P1 ledger + webhooks**, **P2 collectors + capsule** and
**P3 correlator + change set** and **P4 reproduction** are done and verified on
a live Minikube cluster. Everything below was observed, not assumed.

## Verified working

| Check | Result |
|---|---|
| `pytest services` | 78 passed |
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
| **P4 replay path** | `_service_url` + `replay_charge` through a `kubectl port-forward`: 10/10 requests, 0 errors against the healthy revision |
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
| 6 reproduce | isolated namespace, re-apply the captured manifest, assert the same fault class | `reproduce.py` |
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

## Next step: P5 — remediation and verification

1. `remediate.py`: turn the top hypothesis + policy for its fault class into an
   action — `rollback` to `last_good` (the only action that exists today) —
   executed through the same ledger so the rollback is itself a recorded
   deployment.
2. Autonomy ladder: `auto` executes; `assist` writes a proposal and waits for
   `POST /incidents/{id}/apply`; `observe` never acts. Stage 7 detail must say
   which policy fired and why.
3. Stage 8: re-run the replay (or re-check the fault signature for pod-state
   faults) and only then set `incident.verified=true`. A failed verification
   triggers `auto_revert_on_failed_verification` when the guardrail is on.
4. Tests: policy → decision → action with a fake cluster client; the whole
   ladder as a table.

## Environment notes

- Cluster: `minikube -p changemedic` (6 GB / 4 CPU), context `changemedic`.
- Repo venv: `.venv` (Python 3.12 via uv). `/usr/bin/python3` is 3.14 — do not
  use it for pydantic 2.10.
- Images built locally and loaded with `minikube image load`; CI pushes the same
  tags to GHCR.
- Local API for manual testing:
  `CM_DATA_DIR=/tmp/cmdev2 CM_DATABASE_URL=sqlite:////tmp/cmdev2/cm.db CM_MODE=assist .venv/bin/uvicorn changemedic.main:app --app-dir services/changemedic-api --port 8080`
- Local data: `data/` is gitignored; capsules land in `data/capsules/`.
