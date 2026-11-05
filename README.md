# ChangeMedic

**Deployment-aware incident investigation and recovery for Kubernetes.**

ChangeMedic watches a workload, and when it breaks it builds a tamper-evident
**Incident Capsule**, **reproduces the failure in a throwaway namespace**,
applies a **policy-selected fix**, and **proves the fix with the same test that
reproduced the bug**.

The differentiator over "another monitoring dashboard": evidence provenance +
deterministic reproduction + verified fix.

```
Prometheus ─► Alertmanager ─┐
                            ├─► ChangeMedic API ─► Capsule ─► Repro ns ─► Fix ─► Verify ─► Report
GitHub Actions (deploy) ────┘        (FastAPI)         (evidence)  (isolated)  (policy)  (replay)  (MD/JSON)
```

## Why

Deploy-caused incidents are the common failure mode in Kubernetes, and the
diagnosis path (logs → events → rollout history → metrics → "what changed?") is
manual and slow. ChangeMedic automates that path and, critically, produces
*proof* that the proposed fix works.

## Repository layout

| Path | What |
|---|---|
| `services/changemedic-api/` | FastAPI control plane: ledger, collectors, correlator, repro/verify runner, reporting |
| `services/demo-payments-api/` | Intentionally faultable demo workload (the incident subject) |
| `deploy/charts/payments-api/` | Helm chart for the demo workload |
| `deploy/charts/changemedic/` | Helm chart for ChangeMedic itself |
| `deploy/scenarios/` | Values overlays that seed each fault class |
| `deploy/monitoring/` | `PrometheusRule` set + Grafana dashboard for the demo workload |
| `deploy/eks/` | `eksctl` cluster config for the EKS run (later) |
| `scripts/` | Cluster up/down, install, local dev, promotion gate, evaluation |
| `e2e/` | Traffic replay + scenario assertions |
| `docs/` | Architecture, capsule schema, evaluation results, demo script, status |

## Quickstart (Minikube)

```bash
./scripts/cluster-up.sh              # minikube profile "changemedic", 4 CPU / 6 GB
./scripts/build-images.sh            # build both images, load into minikube
./scripts/install.sh                 # installs payments-api + changemedic
./scripts/dev.sh                     # port-forward UI/API on :8080
```

The console is at `http://localhost:8080/`: incident list, stage timeline,
ranked hypotheses with their evidence references, the live traffic measurement,
reproduction and remediation, and the rendered capsule report. Each incident has
its own URL (`#/incidents/<id>`), the list is searchable and filterable by
status, and `j`/`k`, `/` and `r` work as navigation, search and refresh.
`docs/demo.md` is a ten-minute script for showing it.

Then break it:

```bash
./scripts/break.sh s3-oom           # scenario + stop-the-world rollout, reported to the ledger
./scripts/heal.sh                   # rollback, reported to the ledger as `restored`
python e2e/replay.py --base-url http://localhost:8001 --amount 5000   # same test, before/after
./scripts/gate.sh data/capsules/<incident-id>   # may this capsule ship?
```

`scripts/break.sh` applies `deploy/scenarios/<id>.yaml` together with
`_downtime.yaml` so the fault is user-visible instead of hidden behind one
healthy replica; both it and `heal.sh` report through `report-deploy.sh`, so the
ledger always knows which revision is running and which failed. `heal.sh
--revision N` rolls back to a named revision instead of one behind.

## Any-cluster install

ChangeMedic has no Minikube-specific dependency. On EKS, k3s, or any cluster
where you already have a kubeconfig:

```bash
./scripts/install.sh --kubeconfig ~/.kube/eks.yaml --storage-class gp3
```

Images are published to GHCR (`ghcr.io/<owner>/changemedic-*`); for a private
package create a pull secret and set `imagePullSecrets` in `values.yaml`.
`deploy/eks/cluster.yaml` is the reference EKS topology. It has not been
exercised: every result in `docs/evaluation.md` comes from Minikube, and the
charts only promise that they contain nothing Minikube-specific.

## Modes

| Mode | Behaviour |
|---|---|
| `observe` | Collect evidence and report only. No reproduction, no fix. |
| `assist` | Reproduce, propose fix, wait for human approval. **Default.** |
| `auto` | Apply fixes whose policy says `autonomy: auto`. |

Guardrails: allowlisted namespaces, one remediation at a time, verification
required, automatic revert of a fix that fails verification.

## Where the evidence comes from

| Fault class | Evidence that decides it |
|---|---|
| `image_pull`, `crash_loop`, `readiness_failure` | pod state, events, deployment conditions |
| `oom_killed` | `lastState.terminated.reason`, restart count, the memory edit in the change set |
| `code_regression` | live traffic: PromQL when the cluster has Prometheus (`CM_PROMETHEUS_URL`), otherwise a bounded replay of 20 requests. No measurement, no hypothesis. |

`CM_METRICS_SOURCE=auto` (default) tries Prometheus and falls back to the probe.
A `code_regression` is *verified* the same way it was found: stage 8 re-measures
and refuses to certify a fix it could not measure.

## Results

Five scenarios, run end to end on Minikube (`docs/evaluation.md` has the capsule
ids, timings and limitations):

| Scenario | Detected | Reproduced | Action (policy) | Verified |
|---|---|---|---|---|
| S1 image tag does not exist | `image_pull` 0.92 | confirmed | `revert_image` (auto) | 28 s total |
| S2 entrypoint exits 1 | `crash_loop` 0.74 | confirmed | `rollback_release` (approve) | 39 s total |
| S3 memory limit 32Mi | `oom_killed` 0.91 | confirmed | `patch_resources` (approve) | 33 s total |
| S4 readiness path missing | `readiness_failure` 0.71 | confirmed | `rollback_release` (approve) | 27 s total |
| S5 fee regression in v1.1.0 | `code_regression` 0.78 | confirmed | `rollback_release` (approve) | 30 s total |

Every scenario ended `resolved`, `verification.verified=true`, gate open, with a
sealed capsule of 18–20 artifacts.

## Status

P0–P8 are implemented and were verified against a live Minikube cluster; see
`docs/evaluation.md` for the five-scenario run (S1–S5: detected class, confidence,
reproduction, policy, action, verification, gate), `docs/status.md` for what was
observed, `docs/architecture.md` for the 8-stage pipeline and
`docs/capsule-schema.md` for the capsule contract.

## License

Course project (INT334). Not for production use.
