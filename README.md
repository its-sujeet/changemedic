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

The console is at `http://localhost:8080/`: project picker, incident list, stage
timeline, ranked hypotheses with their evidence references, the live traffic
measurement, reproduction and remediation, and the rendered capsule report. Each
project and each incident has its own URL (`#/projects/<slug>`,
`#/projects/<slug>/incidents/<id>`), the list is searchable and filterable by
status, and `j`/`k`, `/`, `r` and `a` (add project) work as navigation, search,
refresh and onboarding. `docs/demo.md` is a ten-minute script for showing it.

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

## Projects

A **project** is one service in one namespace — the unit an alert belongs to,
the unit the ledger is scoped to, and the unit policy is written for. One
ChangeMedic install can watch as many as you register, in the same cluster or
across clusters (a project may name its own `kubeconfig`).

Add one in the console (`+` next to the project picker, or `a`) or over the API:

```bash
curl -s -X POST localhost:8080/projects -H 'content-type: application/json' -d '{
  "name": "Orders API",
  "service": "orders-api",
  "namespace": "orders",
  "environment": "production",
  "probe": {"method": "GET", "path": "/healthz", "expect_status_below": 400}
}'
```

Three things are per project, not per install:

| Per project | Why |
|---|---|
| `probe` | How traffic is generated against *this* service. Without one, measurements are recorded as `unavailable` rather than replaying the demo's `POST /charge` and reporting a 100% error rate that belongs to the probe. |
| `policies` | A copy of `deploy/policies.yaml`, with `guardrails.allowed_namespaces` set to the project's namespace. Copying (not referencing) means adding a project cannot widen another one's guardrails. |
| `kubeconfig` | Which cluster it lives in. Empty means in-cluster / the default kubeconfig. Clients are built per project, so concurrent investigations never share credentials. |

You do not have to declare projects first: a deploy or an alert for an
unregistered `(service, namespace)` registers it on the spot, with the reference
rules scoped to that namespace and no probe. `GET /projects/<slug>/check` is the
onboarding report — probe, policy allowlist, last-good revision, cluster access,
namespace, pods and deployment — and the console's project page renders exactly
that.

In-cluster, the operator `Role` is rendered once per namespace in
`guard.allowedNamespaces`, so a second project needs the namespace added to that
list as well as to the registry:

```bash
./scripts/install.sh --extra-namespace orders
```

A project outside the list can be registered and collected from, but policy
refuses to act in it — the allowlist and the Role come from the same set.

## Try it against a real app

A separate public repo, [`changemedic-demo-app`](https://github.com/its-sujeet/changemedic-demo-app),
contains a faultable FastAPI service, its Helm chart, a GitHub Actions deploy
workflow and a harness (`scripts/onboard.sh`, `probe.sh`, `send-alert.sh`,
`send-push.sh`, `e2e.sh`). It demonstrates the three contracts — probe, labelled
alert, deploy event — that work for any real workload, and was driven end to end
against the EC2 install described in `docs/status.md`.

## Developer onboarding

The project page is also the onboarding page: a developer connects the
repository that deploys their service, installs one generated manifest on their
own deployment, and watches a live measurement — without editing a config map or
asking an operator.

**1. Connect the repository.** The token is write-only: it is stored because
starting a workflow needs it, and the API only ever says `has_token`.

```bash
curl -s -X PUT localhost:8080/projects/orders-api-orders/github \
  -H 'content-type: application/json' -d '{
  "repo": "acme/orders-api",            # owner/name, a clone URL or an SSH remote
  "branch": "main",
  "workflow": "deploy.yml",             # blank = record the commit only
  "token": "ghp_…",                     # repo + workflow scope
  "secret": "the webhook secret"        # blank = CM_GITHUB_SECRET
}'
curl -s -X POST localhost:8080/projects/orders-api-orders/github/test
```

Point the repository's webhook at `POST /webhooks/github` (content type
`application/json`, event `push`); the URL shown in the console comes from
`CM_EXTERNAL_URL` / `externalUrl`, and the card says so when it still points at
localhost, which GitHub cannot reach. A push does exactly two things: the commit is
recorded against the project (evidence for the next incident), and, when a token
and workflow are configured, `workflow_dispatch` starts the deploy pipeline the
team already trusts. ChangeMedic never deploys on its own, and the ledger still
learns the release from `POST /webhooks/deploy` — so "what changed" keeps naming
a Helm revision, not only a commit. The signature is checked with the
connection's secret (falling back to `CM_GITHUB_SECRET`); a repository nobody
connected is answered `200 ignored`, not `404`, so GitHub's delivery log stays
useful.

**2. Install the agent.** `GET /projects/<slug>/agent` renders one applyable
file — a `PrometheusRule` whose alerts carry `service` and `namespace`, and a
`ConfigMap` holding the same probe the project measures with. The console's agent
card lists the alerts, previews the file and downloads it; the manifest is
generated from the project, so it cannot drift from what the service actually
does.

```bash
curl -s localhost:8080/projects/orders-api-orders/agent | jq -r .manifest \
  > orders-api-orders-changemedic-agent.yaml
kubectl apply -f orders-api-orders-changemedic-agent.yaml
```

**3. Watch the pulse.** `GET /projects/<slug>/pulse` replays the project's probe
once and returns the reading (error rate, p95, status codes, first error body),
cached for 5 s in-process so a polling page cannot queue probes. The console's
**Right now** card turns it into one sentence — "All 20 test requests succeeded" —
plus request count, failures and response time, and polls only while the project
page is open, stopping the moment you navigate away.

The page opens with a **Get set up** strip — connect the repository, add the
webhook, install the agent — where each step shows what the API last returned and
jumps to the card that does the work, so "why is this not monitored yet" has one
answer on one screen. Operator material (wiring, setup check, policy,
`policies.yaml`) sits below it, under an **Operator details** label.

### Regression checks after a fix

Stage 8 has two halves: the observed fault must be gone, and the service must
still pass its own checks. Register the checks on the project (console →
*Probe & policies*, or `checks` in `POST /projects`):

```json
[{"name": "health", "path": "/healthz", "expect_status": 200},
 {"name": "charge", "method": "POST", "path": "/charge", "body_contains": "charged"}]
```

A failing check fails the stage even when the fault is gone. With no suite
configured, the stage says so instead of claiming a pass. Synopsis-to-code
mapping: `docs/synopsis-coverage.md`. For a teacher or reviewer, see
`docs/presentation/`: a 10-slide deck with speaker notes, a minute-by-minute
demo script (`TEACHER_GUIDE.md`), a 25-minute live showcase runbook
(`LIVE_DEMO_PLAN.md` and `LIVE_FAULT_DEMO.md`), real console screenshots, and `scripts/demo-showcase.sh` to run the fault demo. A separate developer
portal is served at `/client`: it shows the signed-in client's managed project
wiring, live panels, alerts, notifications and incidents handled by ChangeMedic,
plus a visible 403 scope check for the admin control plane. The monitored demo
application itself serves a frontend at `/` (exposed as `https://demo-<host>/`)
with live 200/500 charge counters for traffic generation.

### Demo controls (admin, opt-in)

For a demo install, `demo.controlsEnabled=true` adds an admin-only **Demo controls**
card to the project page. One click can **break** or **heal** the app (through a
`/control` endpoint on the demo workload), **fire an alert**, **send a push**,
**report a deploy**, or **run the full demo** (break + alert). These build the
same payloads as the real webhooks, use the same pipeline and are written to the
audit log. Disabled by default.

### Built-in real-time monitoring

No monitoring tool is required. ChangeMedic probes **every enabled project**
every 15 s with its configured probe and opens a deduplicated incident by itself
when at least 20% of requests fail (minimum 10 requests). The console shows an
**auto-monitor · every 15s** chip and explains it under **Right now**. The
Prometheus/Grafana layer remains optional for teams that already have it.

Tune it in the chart: `monitor.enabled`, `monitor.intervalSeconds`,
`monitor.errorRate`, `monitor.minRequests`, `monitor.dedupeMinutes`.

### Access control and production mode

By default an install is trusted and single-user (`CM_AUTH_ENABLED=false`). For a
real deployment, enable auth and point the chart at a Secret containing the
bootstrap password and a token encryption key:

```bash
kubectl -n changemedic create secret generic changemedic-auth \
  --from-literal=admin-password='<strong-password>' \
  --from-literal=token-encryption-key="$(openssl rand -base64 32)"

helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  --set auth.enabled=true --set auth.existingSecret=changemedic-auth \
  --set grafana.url=http://grafana.example.com
```

The console then opens on a sign-in screen. Sign-up is **invite-only**: an admin
creates an invite tied to an email and a set of project slugs; a client who redeems
it sees only those projects, their commits, incidents and remediation history.
Sessions are server-side (hashed token, HttpOnly cookie, CSRF header on writes),
and the stored GitHub token and webhook secret are encrypted at rest with the
key above. Webhooks remain signature-authenticated and do not need a session.

`GET /metrics` exposes both the default process metrics and ChangeMedic's own
`cm_*` counters (HTTP requests/latency, incidents, pipeline stages, remediations,
webhooks, deploys, pulse probes). Set `monitoring.serviceMonitor.enabled=true`
to have Prometheus scrape it; `deploy/monitoring/changemedic-admin.json` and the
updated `grafana-dashboard.json` are the admin and client dashboards.

### Dashboards in the console, scoped to the viewer

Grafana is the operator surface; the console has its own copy of both dashboards
over the same PromQL, so a number cannot disagree between them. Press `d` (or the
topbar *dashboards* link): a client sees one section — the project they were
invited to, 10 panels of workload and incident history; an admin sees that project
*and* the **ChangeMedic control plane**, 9 panels of the service investigating
itself. The scope is built server-side from the project row (`auth.assert_project`),
so editing the URL cannot widen it: `GET /dashboards/control-plane` answers `403`
for a client and another project answers `404`. An unreachable Prometheus is
reported on the panel, not as a broken page.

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

P0–P9 are implemented and were verified against a live Minikube cluster; see
`docs/evaluation.md` for the five-scenario run (S1–S5: detected class, confidence,
reproduction, policy, action, verification, gate), `docs/status.md` for what was
observed (including a second project registered by its first deploy and taken
from alert to verified fix without touching the first project's ledger),
`docs/architecture.md` for the project-scoped pipeline and
`docs/capsule-schema.md` for the capsule contract.

## GitHub

| Resource | URL |
|---|---|
| Project repository (public) | https://github.com/its-sujeet/changemedic |
| Clone URL | https://github.com/its-sujeet/changemedic.git |
| Source tree | https://github.com/its-sujeet/changemedic/tree/main |
| Submitted commit | https://github.com/its-sujeet/changemedic/commit/c0d888ac8f90ccb16e6018681f4fc06dc9da1342 |
| CI runs | https://github.com/its-sujeet/changemedic/actions |
| Issues | https://github.com/its-sujeet/changemedic/issues |
| Faultable demo workload | https://github.com/its-sujeet/changemedic-demo-app |
| Demo deployment workflow | https://github.com/its-sujeet/changemedic-demo-app/actions |
| INT 334 project report (DOCX/PDF) | `docs/report/` in this repository |

## License

Course project (INT334). Not for production use.
