# Status / resume note

Last updated: 2026-10-28 16:47 IST

## Where the project is

Phase **P0 (walking skeleton)** and the ingest half of **P1 (ledger)** are done
and verified on a live Minikube cluster. Everything below was observed, not
assumed.

## Verified working

| Check | Result |
|---|---|
| `pytest services` | 45 passed |
| `ruff check .` | clean |
| `helm lint` both charts | pass |
| `helm template` for S1–S5 overlays | pass |
| `./scripts/install.sh` on Minikube 1.35 | payments-api 1/1, changemedic 1/1, PVC bound |
| `POST /webhooks/deploy` | 201, ledger row with image/rev/commit |
| `POST /webhooks/alertmanager` | creates incident, 8 stage rows, dedupes repeat |
| **S5 code regression** | pods Ready at v1.1.0, `/charge` 500, `replay.py` 100% error → fail |
| **S5 after `scripts/heal.sh`** | `replay.py` 0% error → pass (fix proven) |
| **S3 OOM** | `OOMKilled`, exit 137, CrashLoopBackOff |
| **S4 readiness** | pod `Running` 0/1, EndpointSlice `ready=false`, service unreachable |
| **S1 image pull** | `ImagePullBackOff`, `Failed to pull image ... 1.1.0-does-not-exist` |
| **S2 crash loop** | `CrashLoopBackOff`, restarts climbing (2 in 25s) |

All five scenarios are now proven to fail in the intended way, and the demo
workload was rolled back to a healthy revision afterwards (replay 0% errors).

Git: commit `b229eba` on `main`, pushed to `https://github.com/its-sujeet/changemedic` (private).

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

## Next step: P3 — correlate against live revisions

**Done:**
- `collectors/capsule.py` — append-only writer, `seal()`/`verify()`, redaction
- `collectors/k8s.py` — pod inventory, event digest, deployment state, summary
- `policies.py` — autonomy ladder (observe/assist/auto) with explained decisions
- `scripts/snapshot.py` — live cluster -> sealed capsule, verified against a real
  S3 incident: `OK inc-oom-demo: 7 files verified`, `terminated_reasons: [OOMKilled]`,
  `waiting_reasons: [CrashLoopBackOff]`, 11 warning events, `DB_URL` redacted.
- `e2e/fixtures/inc-oom-demo/` — that capsule, kept for offline P3 development.

**Also done (P3 start):** `correlate/engine.py` — 5 fault-class rules, each
hypothesis carrying capsule evidence refs. Against the real S3 capsule it ranks
`oom_killed 0.86` first. 45 tests passing.

**Remaining:**

1. `services/changemedic-api/changemedic/collectors/`
   - `k8s.py`: pods (current + `--previous` logs), events, replicasets,
     deployment, configmaps, env with redaction
   - `helm.py`: `helm history -o json`, `helm get values -o json`
   - `prometheus.py`: `query_range` for error rate, p95, restarts, memory
2. Wire stages 2 and 5 into the pipeline; update `stage_events`.
3. Tests: fixture-driven collector tests with recorded k8s JSON payloads.

## Environment notes

- Cluster: `minikube -p changemedic` (6 GB / 4 CPU), context `changemedic`.
- Repo venv: `.venv` (Python 3.12 via uv). `/usr/bin/python3` is 3.14 — do not
  use it for pydantic 2.10.
- Images built locally and loaded with `minikube image load`; CI pushes the same
  tags to GHCR.
- Local data: `data/` is gitignored; capsules will land in `data/capsules/`.
