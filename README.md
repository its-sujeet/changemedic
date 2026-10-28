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
| `deploy/eks/` | `eksctl` cluster config for the EKS run (later) |
| `scripts/` | Cluster up/down, install, local dev, evaluation |
| `e2e/` | Traffic replay + scenario assertions |
| `docs/` | Architecture, capsule schema |

## Quickstart (Minikube)

```bash
./scripts/cluster-up.sh              # minikube profile "changemedic", 4 CPU / 6 GB
./scripts/build-images.sh            # build both images, load into minikube
./scripts/install.sh                 # installs payments-api + changemedic
./scripts/dev.sh                     # port-forward UI/API on :8080
```

Then break it:

```bash
./scripts/break.sh s3-oom           # applies scenario + stop-the-world rollout
./scripts/heal.sh                   # helm rollback (the manual equivalent of the fix)
python e2e/replay.py --base-url http://localhost:8001 --amount 5000   # same test, before/after
```

`scripts/break.sh` applies `deploy/scenarios/<id>.yaml` together with
`_downtime.yaml` so the fault is user-visible instead of hidden behind one
healthy replica.

## Any-cluster install

ChangeMedic has no Minikube-specific dependency. On EKS, k3s, or any cluster
where you already have a kubeconfig:

```bash
./scripts/install.sh --kubeconfig ~/.kube/eks.yaml --storage-class gp3
```

Images are published to GHCR (`ghcr.io/<owner>/changemedic-*`); for a private
package create a pull secret and set `imagePullSecrets` in `values.yaml`.

## Modes

| Mode | Behaviour |
|---|---|
| `observe` | Collect evidence and report only. No reproduction, no fix. |
| `assist` | Reproduce, propose fix, wait for human approval. **Default.** |
| `auto` | Apply fixes whose policy says `autonomy: auto`. |

Guardrails: allowlisted namespaces, one remediation at a time, verification
required, automatic revert of a fix that fails verification.

## Status

Walking skeleton — see `docs/architecture.md` for the 8-stage pipeline and
`docs/capsule-schema.md` for the capsule contract.

## License

Course project (INT334). Not for production use.
