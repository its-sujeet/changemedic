# Teacher / reviewer guide

This folder contains everything needed to **present ChangeMedic to a teacher or
reviewer** and to answer questions from the code and the live run.

| File | What it is |
|---|---|
| `ChangeMedic-Presentation.pptx` | 43-slide deck, 16:9, with speaker notes on every slide |
| `ChangeMedic-Presentation.pdf` | PDF export of the same deck, for easy sharing |
| `make_presentation.py` | regenerates both files from one source |
| `screenshots/` | three real console screenshots taken from the running production instance |

## The one-sentence story

> ChangeMedic turns a Kubernetes deployment into an **auditable incident**:
> it detects a fault, proves it with evidence from the cluster and the deployment
> ledger, reproduces it in isolation, executes a policy-approved recovery, and
> verifies the fix with fresh traffic — then shows the same numbers to a developer
> and an operator with different scopes.

## How to use the deck

1. Open the PPTX in **Presenter View**; every slide has speaker notes with the
   explanation and the evidence to quote.
2. Slides 1–21 are the story; slides 22–42 are **deep dives** with exact code
   paths, algorithms, queries and configs for questions. Slide 43 closes.
2. Keep the live URL open: `https://43-205-107-5.nip.io`
   (admin `admin@changemedic.local` / `25naI2SsjAhQlAq6PRToPbua`).
3. Demo after slide 11 — the screenshots are only backup if the network fails.
4. Slide 21 states honest gaps; use slides 22–42 if the teacher asks for depth,
   then close on slide 43. Teachers reward a
   precise account of what is and is not implemented.

## Ten-minute demo script

| Time | Action | What to say |
|---|---|---|
| 0:00 | Open console, sign in | "One static file, no CDN or build step. Auth is on; this is an admin session." |
| 0:40 | Press `d` or click **dashboards** | "A developer sees only their project's ten panels. I am admin, so I also see ChangeMedic's own control plane, baselines, Protect state and active alerts." |
| 2:00 | Click the bell | "Alerts come from Prometheus, notifications are derived from the incident timeline, so they cannot disagree. Both are filtered by project membership server-side." |
| 2:45 | Open an incident → **Evidence** → **Capsule** | "The capsule is sealed with `manifest.sha256` and verified at stage 5. It contains pods, events, env, metrics, the change set and hypotheses." |
| 3:40 | **AI review (advisory)** | "A model explains the same evidence. It is advisory: it cannot change `fault_class` or touch the cluster." |
| 4:15 | Show Grafana link | "Same PromQL, same numbers; Grafana is the operator surface with editable variables, so it is not the developer surface." |
| 4:45 | Switch to a client account | "Invited to one project only: own dashboard 200, control plane 403, other project 404." |
| 5:30 | Run the failure chain | "./scripts/break.sh s5-code-regression" then show the new incident appear within ~30 s. |
| 6:30 | Show stages | "Collect, correlate, hypothesize, capsule, reproduce. The diff is against the last-good ledger row, not a guess from pod state." |
| 7:30 | Approve and apply | "Policy says approve in assist mode. The rollback is real Helm, then stage 8 waits for fresh traffic and replays HTTP plus Loki log checks." |
| 8:30 | Show resolved incident | "`0% error rate over the last 60s; 4/4 regression checks passed`, `verified=true`." |
| 9:15 | Show `verify-monitoring.sh` output | "Targets, rules, series, every panel and client scoping are a script, not a claim." |
| 9:45 | State the gaps | "Shirudo needs a signed-loader kernel and TPM; HA is two replicas on one node; the AI bridge uses a free tier." |

## Expected evidence to quote

```
275 tests passed (SQLite and Postgres)
9 CI jobs green
verify-monitoring.sh: 3/3 targets, 6/6 rules, Grafana 10/10 + 9/9 panels,
                      console 10/10 + 9/9, client 200 own / 403 control plane / 404 other
live incident: inc-20261128-105353-cf6a
  trigger: logwatch (server_error burst, 40 lines / 2m)
  classify: code_regression 0.78 from 4 changed fields + log signature
  reproduce: cm-repro-20261128-105353-cf6a
  remediate: helm rollback checkout-api -> revision 1
  verify: 0% error rate over 60s, 4/4 regression checks passed, resolved/verified=true
```

## Likely questions and precise answers

**Why not just use Grafana for developers?**
Its variables are plain textboxes — a client could retype `$namespace` and read
another team's series. The console's queries are built from the project row by
`auth.assert_project`; there is no request parameter to edit.

**How do you know the fix worked, not just that the pod is Ready?**
Stage 8 waits 75 s, reads a 1-minute Prometheus window, requires 0% errors, then
replays the project's HTTP regression checks and any Loki `log_absent` checks.
A rollback that removes 5xx but leaves the exception fails verification.

**What if Prometheus is down?**
The built-in watcher still probes projects; dashboards show a per-panel detail;
stage 2 can fall back to a bounded replay; no endpoint returns a 500 because a
metrics backend is unavailable.

**Is the AI in control?**
No. It writes an `AiReview` row and suggests checks. The deterministic rule
engine owns `fault_class`; the policy engine owns actions. Patch proposals are
built offline, tested, and never deployed by the model.

**Why not EKS/ECR?**
The AWS identity is denied `eks:*`/`ecr:*`/`s3:*`, so production runs on EC2 +
k3s, images are built on the node, and backups live on a second EBS PVC. The
charts have no Minikube-specific dependency.

**Is it highly available?**
Two API replicas with a PDB and database leases, so no singleton job runs twice.
It is still one physical node and one failure domain; true HA requires moving the
job queue to a shared lock and a second node.

**What is Shirudo doing here?**
It is an eBPF platform for signed, attested runtime micropatches. ChangeMedic
reads its attestation state read-only in the Protect card. Enforcement is not
installed here because the EC2 kernel lacks the signed-loader ABI and a TPM 2.0.

## What the deep-dive appendix covers

Slides 22–42 answer the questions a teacher is likely to ask: the data model,
full API surface, exact collection artefacts, the change-set algorithm, the
correlation rule table, capsule hashing, reproduction guardrails, policy YAML
logic, verification maths, session/CSRF design, alert routing, the ten PromQL
panels, Loki query shapes, production topology, database leases, the AI provider
contract, the offline patch sandbox, the Shirudo integration contract, the test
matrix and an evidence index. Each slide quotes exact field names, commands and
outputs instead of adjectives.

## Rebuilding the deck

```bash
.venv/bin/python docs/presentation/make_presentation.py
# output: ChangeMedic-Presentation.pptx + .pdf in this folder
```

Requires `python-pptx` (installed in `.venv`) and `soffice` for the PDF export.
