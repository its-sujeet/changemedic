# Synopsis → implementation coverage

This file maps every claim in the project synopsis to the code that implements
it and to the evidence that proves it. It exists so that a reviewer can check a
sentence without reading 12,000 lines of Python, and so that a gap is visible
before a demonstration rather than during one.

Status legend:

| status | meaning |
|---|---|
| **verified** | executed on a live cluster (EC2/k3s, or minikube where AWS was unavailable); the run is recorded in `docs/status.md` |
| **code + tests** | implemented and covered by the test suite; not yet exercised on the live cluster |
| **optional** | supported but not required for ChangeMedic to work |

## Objectives

| # | Synopsis claim | Implementation | Evidence | Status |
|---|---|---|---|---|
| 1 | *Automate incident evidence collection and analysis* | `pipeline.py` stages 2–5; `collectors/k8s.py` (pods, events, deployments, env); `collectors/capsule.py` (sealed, hashed capsule); `correlate/` (rule engine) | Incident `inc-20261117-200313-9089` produced an 8-file capsule with pod inventory, events, deployment state, env, metrics, changeset and hypotheses | **verified** |
| 2 | *Correlate application failures with deployment changes* | `changeset.py` diffs the last-good and current ledger rows; `correlate/` scores the diff against the observed fault; `routers/integrations.py` links commits to the same-SHA ledger revision | Incident classified `code_regression` (`confidence` recorded) from a single image-tag change | **verified** |
| 3 | *Reproduce selected failures in isolated environments* | `reproduce.py`: plan → guardrail check → a fresh `cm-repro-<incident>` namespace with a deny-all NetworkPolicy → replay the failing manifest → run the project's probe → tear down | Live run: stage 6 reported `code_regression reproduced in cm-repro-20261118-060144-dece`, then the namespace was deleted. Refused (stage 6 `skipped`) when the namespace is outside `guardrails.allowed_namespaces`, the image is not pinned, no probe exists, or the manifest carries no workload | **verified** |
| 4 | *Validate fixes through automated regression testing* | Stage 8: `remediation.verify` proves the observed fault gone, then replays the project's **regression suite** (`regression.py`: HTTP checks with expected status/body) | Live run: `0% error rate over the last 60s (prometheus measurement); 2/2 regression checks passed` after the rollback, incident `resolved`. A failing check fails the stage even when the fault is gone (`tests/test_regression.py`) | **verified** |
| 5 | *Integrate Kubernetes, CI/CD, Helm, and monitoring tools* | Kubernetes API (`kube.py`), GitHub Actions + webhooks (`routers/webhooks.py`, `github.py`), Helm (`remediation.py`, chart, demo chart), Prometheus (`metrics.prometheus_reading`), Grafana (dashboards), in-console dashboards (`dashboards.py`, `routers/dashboards.py`) | GitHub push `78fafff` → webhook → commit → `workflow_dispatch` deploy → ledger; `helm rollback` executed by the service | **verified** (Prometheus/Grafana: see stack table) |

## Technology stack

| Item | Where it is used | Status |
|---|---|---|
| **Scoped dashboards + telemetry** | in-console dashboards, Alloy/Loki log agent, baselines and Protect posture are implemented and verified on a fresh EC2/k3s install | **verified** — see P13, P15 and P16 in `docs/status.md` |
| **Docker** | API image, demo workload image, both built on the instance and imported into containerd | **verified** |
| **Kubernetes** | k3s v1.37.2 on an EC2 `t3.large`; all collection, reproduction and remediation go through the API | **verified** — production instance `i-0df53b6329b83db77` (`13.127.104.120`), see P14 in `docs/status.md` |
| **Python (FastAPI)** | `services/changemedic-api` — 9 routers, SQLAlchemy models, background monitor | **verified** |
| **GitHub Actions** | `.github/workflows/ci.yml` (tests, lint, helm); demo repo `deploy.yml` (`workflow_dispatch`, `helm upgrade --install`) | **verified** |
| **Helm** | `deploy/charts/changemedic`; demo chart `charts/checkout-api`; `helm rollback` used as a remediation action | **verified** |
| **Prometheus** | `metrics.py` queries it when `CM_METRICS_SOURCE=prometheus\|auto`; `templates/servicemonitor.yaml` exposes `cm_*`; `demo-podmonitor.yaml` scrapes the demo workloads; `prometheus-rules.yaml` fires the six scenarios | **verified** — kube-prometheus-stack 93.4.0 installed with `deploy/monitoring/stack-values.yaml`; `scripts/verify-monitoring.sh` reports 3/3 scrape targets up, 6/6 rules loaded, 362 `cm_*` series, 7 demo `http_requests_total` series. `HighErrorRate` fired and opened incident `inc-20261118-073538-b00b`, and stage 2 read the error rate from Prometheus (`source: prometheus`, `window_seconds: 300`) |
| **Grafana** | `deploy/monitoring/changemedic-admin.json`, `grafana-dashboard.json`, loaded by the Grafana sidecar | **verified** — both dashboards provisioned in the live Grafana; `scripts/verify-monitoring.sh` queries every panel through `/api/ds/query` and requires data: 10/10 client panels and 9/9 admin panels returned series |
| **Scoped dashboards in the console** | `dashboards.py` (same PromQL as the two Grafana dashboards), `routers/dashboards.py` (`/dashboards/projects/{slug}`, `/dashboards/control-plane`) | **verified** — the scope is built from the project row, not from a request parameter. Live: admin gets 10 project panels and 9 control-plane panels; an invited client gets their own project (200) and is refused the control plane (403) and another project (404); `verify-monitoring.sh` re-runs all of it |

## What the synopsis promises that the build does *more* than it

- **No monitoring tool required.** The synopsis implies Prometheus/Alertmanager
  drive detection. The service now also probes every project itself every 15 s
  (`monitor.py`) and opens a deduplicated incident on its own. Prometheus
  remains supported, not required.
- **Evidence is tamper-evident.** The capsule carries a file inventory with
  hashes and `capsule.verify()` runs at stage 5; a broken capsule is reported,
  not silently trusted.
- **Policy is data, not code.** Every action passes `policies.decide()` with an
  autonomy level (`auto` / `approve` / `never`) and a namespace guardrail, so
  the same install can be a demo or a guarded production tool.

## Honest gaps before the demonstration

| Gap | Effect if asked | Closing action |
|---|---|---|
| The account denies `eks:*`, `ecr:*` and `s3:*` | no EKS/ECR; production is EC2 + k3s, images built on the node | `deploy/production/install.sh` on any EC2 instance with those EC2 permissions; EKS needs a policy change, not a code change |
| Single node, one API replica | A node failure is an outage | Postgres + TLS + backups are in place; HA needs the in-process job queue moved to a shared lock, documented in `deploy/production/README.md` |

## Demonstration sequence (≈10 minutes)

1. **Console** — `https://13-127-104-120.nip.io` (production, Elastic IP) → sign in. Topbar shows mode, project,
   and `auto-monitor · every 15s`.
2. **Onboarding** — project page shows probe, regression checks, policies.
3. **Real deployment** — push to `its-sujeet/changemedic-demo-app`; the commit
   appears on the project page with its release badge.
4. **Failure** — *Demo controls → Break app*. Say nothing else; the watcher
   opens an incident within 15 s (stage 1–5 fill in as it runs).
5. **Capsule** — open the incident: artefacts, changeset, hypothesis and
   confidence are visible, with the report rendered from the same evidence.
6. **Reproduce** — stage 6 creates the isolated namespace and replays the probe.
7. **Remediate** — approve the `helm rollback`; stage 7 records the action, the
   ledger gets a new revision.
8. **Verify** — stage 8 shows the fault gone *and* `2/2 regression checks
   passed`.
9. **Metrics** — `http://<host>:30080/metrics/` shows `cm_incidents_total`,
   `cm_monitor_checks_total`, `cm_deployments_total`, stage histograms.
10. **Dashboards** — press `d` (or the topbar *dashboards* link): a developer
    sees exactly one section, their own project's panels; an admin sees the
    project *and* **ChangeMedic control plane** (request rate, stage p95,
    incidents, remediations, webhooks, pulse, memory). Then open the same panels
    in Grafana: the numbers agree because the PromQL is the same.
11. **Proof, not assertion** — `./scripts/verify-monitoring.sh` re-checks
    targets, loaded rules, series, every Grafana panel, the console's panels,
    and that a client is refused the control plane, and exits non-zero if any
    of it is missing.
