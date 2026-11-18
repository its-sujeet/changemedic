# Synopsis → implementation coverage

This file maps every claim in the project synopsis to the code that implements
it and to the evidence that proves it. It exists so that a reviewer can check a
sentence without reading 12,000 lines of Python, and so that a gap is visible
before a demonstration rather than during one.

Status legend:

| status | meaning |
|---|---|
| **verified** | executed on the live EC2/k3s install; the run is recorded in `docs/status.md` |
| **code + tests** | implemented and covered by the test suite; not yet exercised on the live cluster |
| **optional** | supported but not required for ChangeMedic to work |

## Objectives

| # | Synopsis claim | Implementation | Evidence | Status |
|---|---|---|---|---|
| 1 | *Automate incident evidence collection and analysis* | `pipeline.py` stages 2–5; `collectors/k8s.py` (pods, events, deployments, env); `collectors/capsule.py` (sealed, hashed capsule); `correlate/` (rule engine) | Incident `inc-20261117-200313-9089` produced an 8-file capsule with pod inventory, events, deployment state, env, metrics, changeset and hypotheses | **verified** |
| 2 | *Correlate application failures with deployment changes* | `changeset.py` diffs the last-good and current ledger rows; `correlate/` scores the diff against the observed fault; `routers/integrations.py` links commits to the same-SHA ledger revision | Incident classified `code_regression` (`confidence` recorded) from a single image-tag change | **verified** |
| 3 | *Reproduce selected failures in isolated environments* | `reproduce.py`: plan → guardrail check → a fresh `cm-repro-<incident>` namespace with a deny-all NetworkPolicy → replay the failing manifest → run the project's probe → tear down | Reproduction is refused (stage 6 `skipped`) when the namespace is outside `guardrails.allowed_namespaces`, the image is not pinned, or no probe exists | **code + tests** |
| 4 | *Validate fixes through automated regression testing* | Stage 8: `remediation.verify` proves the observed fault gone, then replays the project's **regression suite** (`regression.py`: HTTP checks with expected status/body) | Stage 8 fails when a check fails even if the fault is gone (`tests/test_regression.py`); suite is editable per project in the console | **code + tests** |
| 5 | *Integrate Kubernetes, CI/CD, Helm, and monitoring tools* | Kubernetes API (`kube.py`), GitHub Actions + webhooks (`routers/webhooks.py`, `github.py`), Helm (`remediation.py`, chart, demo chart), Prometheus (`metrics.prometheus_reading`), Grafana (dashboards) | GitHub push `78fafff` → webhook → commit → `workflow_dispatch` deploy → ledger; `helm rollback` executed by the service | **verified** (Prometheus/Grafana: see stack table) |

## Technology stack

| Item | Where it is used | Status |
|---|---|---|
| **Docker** | API image, demo workload image, both built on the instance and imported into containerd | **verified** |
| **Kubernetes** | k3s v1.37 on a `t3.large`; all collection, reproduction and remediation go through the API | **verified** |
| **Python (FastAPI)** | `services/changemedic-api` — 9 routers, SQLAlchemy models, background monitor | **verified** |
| **GitHub Actions** | `.github/workflows/ci.yml` (tests, lint, helm); demo repo `deploy.yml` (`workflow_dispatch`, `helm upgrade --install`) | **verified** |
| **Helm** | `deploy/charts/changemedic`; demo chart `charts/checkout-api`; `helm rollback` used as a remediation action | **verified** |
| **Prometheus** | `metrics.py` queries it when `CM_METRICS_SOURCE=prometheus\|auto`; `templates/servicemonitor.yaml` exposes `cm_*`; `prometheus-rules.yaml` fires the five scenarios | **code + tests** — integration is complete, the stack itself was not installed on the last instance. `deploy/monitoring/stack-values.yaml` now installs it in one command |
| **Grafana** | `deploy/monitoring/changemedic-admin.json`, `grafana-dashboard.json`, loaded by the Grafana sidecar | **optional** — JSON validated and referenced by the chart (`grafana.url`); not rendered on the last instance |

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
| Prometheus/Grafana never installed on the last instance | A reviewer asking to *see* Grafana sees JSON files, not a dashboard | one command: `helm upgrade --install monitoring … -f deploy/monitoring/stack-values.yaml` (≈4 min on `t3.large`) |
| Reproduction (stage 6) exercised by tests, not on the live demo project | Cannot show a live isolated reproduction | one click on the incident page; the demo project's policies already allow its namespace |
| Regression suite empty on the demo project | Stage 8 reports "no regression checks configured" | register `GET /healthz` + `POST /charge` checks (console → *Probe & policies*) |
| Single node, SQLite | Fine for a demo, not for HA | documented as the P12 roadmap in `docs/status.md` |

## Demonstration sequence (≈10 minutes)

1. **Console** — `http://<host>:30080` → sign in. Topbar shows mode, project,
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
10. **Grafana** (if installed) — the admin dashboard shows the same incident as
    a spike with the remediation markers.
