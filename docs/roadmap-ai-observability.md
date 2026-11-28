# Roadmap — telemetry agents, AI in the pipeline, and runtime patches

Status: **Phases 0–3, 5, 6 and HA implemented and proven**; Phase 4 (Shirudo) is
being built in the documented software-TPM VM because the EC2 kernel has no
signed-loader ABI. `docs/status.md` P15/P16 records the live
runs, including a fresh-instance deployment and an all-layers S5 incident with
a log-signature regression check. The AI review remains advisory; free-tier
model output is validated and retried, and a failed review never affects the
incident's deterministic classification or remediation.

This plan extends what already works: Prometheus alerts, the built-in watcher, the
deployment ledger, 8-stage investigation, scoped console/Grafana dashboards, and
the proven alert → rollback → verify chain. Two gaps are in scope:

1. **Telemetry**: no host agent / log pipeline (the Splunk-Universal-Forwarder-shaped
   piece). Add Grafana Alloy + Loki and feed log alerts back into the same webhook.
2. **AI + runtime patching**: the correlator is deterministic rules over ledger diffs.
   Add an AI *advisor* (read-only first), then AI-*authored* patches, then use
   [shirudo](https://github.com/shirudo-dev/shirudo) to sign, deliver, enforce and
   attest small runtime mitigations while the durable fix still goes through CI.

## Non-negotiable rules

- The AI never calls `kubectl apply`, `helm upgrade`, or edits production config
  directly. It proposes diffs, evidence summaries and candidate patches only.
- Every change that reaches a cluster goes through `scripts/ci-deploy.sh` /
  `report-deploy.sh`, so the ledger stays the ground truth for correlation.
- A patch is not applied because an LLM said so: it must build, pass tests, be
  reviewed (human or a second independent checker), be signed, have a rollback,
  and pass stage 8 verification.
- Shadow mode first: for one full incident, AI output is recorded next to the
  deterministic answer and compared before it is shown to users.
- Shirudo upatches are containment, not the permanent fix. The permanent fix is a
  commit + CI deploy; the upatch buys time or blocks a vulnerable path.

## Phase 0 — unfreeze and baseline (≈20 min)

| Step | Action | Done when |
|---|---|---|
| 0.1 | Start `i-0df53b6329b83db77`, confirm EIP `13.127.104.120` and kubeconfig/SAN still valid | `kubectl get nodes` Ready over the public API |
| 0.2 | Heal the paused demo: record a healthy `payments-api` deploy to the ledger, then `./scripts/heal.sh`, resolve the open `inc-20261126-111604-9c58` | project green, no open incidents |
| 0.3 | Re-run `./scripts/verify-monitoring.sh` with `CM_URL`/`CM_PROM_URL`/`CM_API_URL` | `monitoring verified` |
| 0.4 | Capture a clean baseline: current panel counts, rule list, ledger rows | written into `docs/status.md` |

## Phase 1 — host agent + logs (≈half a day)

| Step | Action | Done when |
|---|---|---|
| 1.1 | Deploy **Grafana Alloy** as a DaemonSet on k3s: node metrics, `/var/log` and container log tailing, OTLP export | Alloy pod Running, `targets` visible in Grafana |
| 1.2 | Deploy **Loki** with 7-day retention on a PVC; add it as a Grafana datasource | Loki `Ready`, `count_over_time({namespace="demo"}[5m]) > 0` |
| 1.3 | Add Loki alert rules (log burst of `panic`/`Traceback`/`status=500`) → Alertmanager route → `POST /webhooks/alertmanager` | a synthetic log burst creates an incident with `trigger_source=alertmanager` |
| 1.4 | Add log evidence to the capsule: stage `collect` stores a bounded LogQL query result for the incident window | capsule has `logs/result.json`, hashed like the other artefacts |
| 1.5 | Document and gate it in `scripts/verify-monitoring.sh` | the script checks Alloy target, Loki series, and the log-rule group |

Resource guard: cap Loki retention and ingestion rate; t3.large has 8 GB. No Tempo
or ClickHouse/SigNoz in this phase.

## Phase 2 — AI advisor in shadow mode (≈half a day)

No cluster writes. New module `changemedic/ai.py` + `POST /incidents/{id}/ai-review`
(admin only), with the model call behind an interface so it can be a local model or
an API. Input: the capsule's evidence inventory (no raw secrets), the ledger diff,
the deterministic hypothesis and the restricted Prometheus/LogQL readings.

| Step | Action | Done when |
|---|---|---|
| 2.1 | Add `ai_review` table: incident id, model, input hash, output JSON, latency, cost, verdict | migrations + tests pass on SQLite and Postgres |
| 2.2 | Implement `review(capsule, diff, observation)` → `{summary, fault_class, confidence, next_checks, risk}`; structured output, schema-validated | unit tests with a fake model; no network in CI |
| 2.3 | Run it on the last five incidents in shadow mode; compare with recorded `fault_class`/`confidence` | a comparison table in `docs/evaluation.md`; disagreements listed |
| 2.4 | Surface it in the capsule tab as *AI review (advisory)*, clearly separate from the rule engine | console shows both; no action button enabled |

Acceptance: zero writes from the AI path; all model calls traced with input hash so
a reviewer can reproduce them. If the advisor can't beat the rules on the five
cases, keep it as explanation-only.

## Phase 3 — AI-authored patches, offline (≈1 day)

| Step | Action | Done when |
|---|---|---|
| 3.1 | Define a patch contract: `PatchProposal(incident_id, base_commit, files[], diff, test_commands, risk, rollback)` | schema + tests |
| 3.2 | Build a sandboxed worker: fresh clone at `base_commit`, no kubeconfig, no cloud credentials, network egress off; an agent generates the diff there | worker cannot reach the cluster even if prompted |
| 3.3 | Two independent checks before a proposal is accepted: project test suite + a second model/rule reviewer (or human) | failed checks mark the proposal `rejected`, never `ready` |
| 3.4 | Show proposals in the console with diff, test output and a single **Approve for canary** action (creates a PR, does not deploy) | approved proposal produces a commit/PR in the demo app repo |
| 3.5 | Rehearse with S5 (`image.tag 1.1.0` fee bug): AI must produce a minimal fee-cap fix, tests pass, PR created | end-to-end trace in `docs/evaluation.md` |

This phase never touches a running pod. It reuses the existing policy engine:
`autonomy=approve` stays approve.

## Phase 4 — Shirudo for runtime mitigations (≈1–2 days, gated)

What Shirudo actually is: a BSD-2 eBPF security platform that restricts BPF loads to
signed loaders, ships signed micropatches (**upatches**) pulled from an OCI registry,
and produces TPM-signed attestation evidence. It is **pre-release** and production
targets need a kernel with the signed-loader ABI plus shirudo's kernel patches and a
TPM 2.0. A stock Ubuntu EC2 kernel does not meet that, so start in the documented
local VM with a software TPM.

| Step | Action | Done when |
|---|---|---|
| 4.1 | Bring up the Shirudo quickstart VM (software TPM); build/sign a trivial `kernel-obs` upatch, pull it, read `shirudo status` and `shirudo attest` | signed upatch loaded, attestation verifies offline |
| 4.2 | Model the operator/target split: EC2 node = target later, operator keys stay off the node; OCI registry for packages (local registry for dev — GHCR/ECR are denied on this IAM) | key custody and registry path documented |
| 4.3 | AI writes a *candidate upatch* for one containment case (e.g. block a vulnerable syscall path or guard a Java method). Same sandbox + review rules as Phase 3; output is a Shirudo Beefile/upatch tree, signed only by the operator key | candidate builds in the VM, unsigned loads are refused |
| 4.4 | Wire ChangeMedic to Shirudo telemetry: upatch state and keepalive/OTLP events land in the capsule; stage 7 can *request* a mitigation but still needs approval | capsule records `shirudo/state.json`, signed evidence verified |
| 4.5 | Decide on the real EC2 target: requires patched kernel + TPM 2.0. If unavailable, run Shirudo on a separate hardened node and keep ChangeMedic's Helm rollback as the production remediation | decision recorded in `docs/status.md`, no silent downgrade |

Guardrails: no unsigned loaders, no auto-signing, no kernel patch on the control-plane
node without a tested rollback path and a maintenance window.

## Phase 5 — protect / detect earlier (≈1 day)

| Step | Action | Done when |
|---|---|---|
| 5.1 | Baseline normal series per project (request rate, error rate, latency, restart count) from Prometheus; flag sustained deviation as a *warning* observation, not an incident | a dashboard panel shows the deviation without opening incidents |
| 5.2 | Correlate deploy events with log anomalies from Loki in the decide step; add a policy condition for "new error signature after a deploy" | a synthetic deploy + log burst produces a proposed investigation |
| 5.3 | Add a **Protect** card: current Shirudo upatches, attestation age, unsigned-load attempts, and policy drift | visible to admin, read-only |
| 5.4 | Extend the regression suite with "no new error signature" checks from Loki | stage 8 fails when the fix removes 5xx but leaves the log error burst |

## Phase 6 — proof and handover (≈half a day)

1. Repeat the flagship S5 demo with all three layers visible:
   `ci-deploy.sh` → fault → Loki log alert/monitor → incident → deterministic
   correlation **and** AI review → reproduction → approved mitigation (Helm rollback
   and, in the Shirudo VM, a signed upatch) → stage 8 verify.
2. Record exact IDs, latency, and panel numbers in `docs/status.md` and
   `docs/evaluation.md`; add the console/Grafana screenshots.
3. Add CI jobs: Alloy/Loki manifest lint, AI schema tests with a fake model,
   Shirudo upatch build check in the VM where feasible.
4. Update `docs/synopsis-coverage.md` with the new claims and their evidence; nothing
   that was not executed is marked **verified**.

## Open decisions to settle when we start

- **Model**: decided for the first pass — run the same `opencode2api` bridge on
  the EC2 node itself (`deploy/ai/install-bridge.sh`), no SSH tunnel and no
  workstation dependency. ChangeMedic reaches it at `http://<node-ip>:10181/v1`
  with a key from Secret `changemedic/ai-key`; the verified model is
  `hy4-flash-free`. It is a hosted-model bridge using OpenCode's anonymous lane,
  so free-tier rate limits still apply; swap `CM_AI_MODEL`/`CM_AI_URL` without
  code changes when a dedicated model is available.
- **Registry for upatches**: local OCI registry on the dev VM, or request ECR rights.
- **Target for Shirudo**: separate hardened node (recommended) vs patching the EC2
  kernel. The latter needs a tested rollback and a maintenance window.
- **AI authority level**: advisory forever for kernel patches; for application code
  it may reach "approved PR" but never "auto-merge + deploy" until the shadow data
  justifies it.
