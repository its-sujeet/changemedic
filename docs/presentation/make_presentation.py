#!/usr/bin/env python3
"""Generate the teacher-facing ChangeMedic deck (PPTX + PDF).

Run from the repo root:
    .venv/bin/python docs/presentation/make_presentation.py

The source of truth for the numbers quoted here is docs/status.md (P0–P18).
Every slide carries speaker notes with the explanation and evidence.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

HERE = Path(__file__).resolve().parent
PPTX = HERE / "ChangeMedic-Presentation.pptx"
PDF = HERE / "ChangeMedic-Presentation.pdf"
SHOTS = HERE / "screenshots"

BG = RGBColor(8, 12, 18)
PANEL = RGBColor(14, 22, 33)
ACCENT = RGBColor(110, 168, 254)
FG = RGBColor(232, 239, 247)
DIM = RGBColor(147, 166, 185)
OK = RGBColor(69, 212, 131)
WARN = RGBColor(245, 184, 61)
BAD = RGBColor(255, 107, 107)

prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
BLANK = prs.slide_layouts[6]


def box(slide, x, y, w, h, fill=PANEL, line=None, radius=True):
    kind = MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    if line is None:
        shape.line.fill.background()
    else:
        shape.line.color.rgb = line
        shape.line.width = Pt(1)
    return shape


def text(slide, x, y, w, h, value, size=16, color=FG, bold=False, align=PP_ALIGN.LEFT, font="Calibri"):
    frame = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)).text_frame
    frame.word_wrap = True
    frame.margin_left = Inches(0.04)
    frame.margin_right = Inches(0.04)
    frame.margin_top = Inches(0.02)
    frame.margin_bottom = Inches(0.02)
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE if size >= 18 else MSO_ANCHOR.TOP
    p = frame.paragraphs[0]
    p.text = value
    p.alignment = align
    p.font.size = Pt(size)
    p.font.bold = bold
    p.font.color.rgb = color
    p.font.name = font
    return frame


def slide(title, notes, *, kicker=""):
    s = prs.slides.add_slide(BLANK)
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = BG
    box(s, 0, 0, 13.333, 0.08, ACCENT, radius=False)
    if kicker:
        text(s, 0.6, 0.28, 12, 0.3, kicker.upper(), 11, ACCENT, True)
    text(s, 0.6, 0.55, 12.1, 0.65, title, 28, FG, True)
    text(s, 0.6, 7.15, 12, 0.22, "ChangeMedic · deployment-aware incident investigation and recovery", 9, DIM)
    s.notes_slide.notes_text_frame.text = notes
    return s


def bullets(items, *, x=0.8, y=1.45, w=11.8, size=16, gap=0.56):
    s = prs.slides[-1]
    for i, item in enumerate(items):
        if isinstance(item, tuple):
            head, body = item
        else:
            head, body = "", item
        top = y + i * gap
        text(s, x, top, 0.3, 0.4, "•", size, ACCENT, True)
        if head:
            text(s, x + 0.35, top, 3.0, 0.4, head, size, FG, True)
            text(s, x + 3.35, top, w - 3.35, 0.5, body, size - 1, DIM)
        else:
            text(s, x + 0.35, top, w - 0.35, 0.5, body, size, FG)


def code(value, *, x=0.8, y=1.5, w=11.7, h=4.8, size=12):
    return text(prs.slides[-1], x, y, w, h, value, size, FG, font="Consolas")


def table(headers, rows, *, x=0.6, y=1.45, w=12.1, widths=None, size=11.5, h=4.9):
    s = prs.slides[-1]
    shape = s.shapes.add_table(len(rows) + 1, len(headers), Inches(x), Inches(y), Inches(w), Inches(h))
    tbl = shape.table
    if widths:
        for col, pct in zip(tbl.columns, widths, strict=False):
            col.width = Inches(w * pct)
    for c, head in enumerate(headers):
        cell = tbl.cell(0, c)
        cell.text = head
        cell.fill.solid()
        cell.fill.fore_color.rgb = ACCENT
        for p in cell.text_frame.paragraphs:
            p.font.size = Pt(size)
            p.font.bold = True
            p.font.color.rgb = BG
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            cell = tbl.cell(r, c)
            cell.text = str(value)
            cell.fill.solid()
            cell.fill.fore_color.rgb = PANEL if r % 2 else BG
            for p in cell.text_frame.paragraphs:
                p.font.size = Pt(size)
                p.font.color.rgb = FG if c == 0 else DIM
    return tbl


def image(name, caption, notes, *, title):
    s = slide(title, notes)
    path = SHOTS / name
    pic = s.shapes.add_picture(str(path), Inches(1), Inches(1.35), height=Inches(4.95))
    pic.left = int((prs.slide_width - pic.width) / 2)
    text(s, 1.0, 6.6, 11.3, 0.35, caption, 11, DIM, align=PP_ALIGN.CENTER)


# ── 1. Title ───────────────────────────────────────────────────────────────
s = slide(
    "ChangeMedic",
    "Introduce yourself and state the thesis: this is a working incident "
    "investigation and recovery service, not a slide-only design. Every claim "
    "in the synopsis is tied to a live run recorded in docs/status.md.",
    kicker="synopsis presentation · live proof",
)
box(s, 0.8, 1.6, 11.7, 2.0)
text(s, 1.1, 1.9, 11.1, 0.8, "Deployment-aware incident investigation and recovery", 30, FG, True)
text(s, 1.1, 2.85, 11.1, 0.5, "Detect → correlate → reproduce → remediate → verify → explain", 19, ACCENT)
bullets(
    [
        "Runs on EC2 + k3s with Postgres, Prometheus, Grafana, Alloy and Loki.",
        "Console is one static file; no CDN and no build step.",
        "Admin and developer views are scoped from the project row, not the URL.",
    ],
    y=4.1,
    size=15,
    gap=0.5,
)

# ── 2. Problem ─────────────────────────────────────────────────────────────
slide(
    "The problem we set out to solve",
    "A monitoring alert says WHAT broke, not WHY. To answer why you normally "
    "need to grep logs, remember the last deploy, reproduce locally, and hope "
    "the rollback worked. ChangeMedic turns that ad-hoc process into an "
    "auditable pipeline with evidence and a verifiable outcome.",
)
bullets(
    [
        ("Alerts alone", "tell you a service is failing, not which change caused it."),
        ("Dashboards alone", "show symptoms, not causality or a recovery decision."),
        ("Manual rollback", "is fast but unverified — it may leave the fault in place."),
        ("Our answer", "connect the deployment ledger to evidence, then prove the fix."),
    ],
    size=17,
    gap=0.75,
)

# ── 3. Objectives ──────────────────────────────────────────────────────────
slide(
    "Synopsis objectives → implemented → proven",
    "Read the table left to right: each synopsis sentence has code and a live "
    "run. Status legend in docs/synopsis-coverage.md separates 'verified' from "
    "'code + tests'; nothing is marked verified without execution.",
)
table(
    ["Objective", "Implementation", "Evidence"],
    [
        ["Automate evidence collection", "collectors/k8s.py, sealed capsule", "8–17 artefacts, integrity OK"],
        ["Correlate failures with changes", "changeset.py + correlate/engine.py", "code_regression 0.78 from 4 edits"],
        ["Reproduce in isolation", "reproduce.py, cm-repro-* namespace", "stage 6 done, namespace torn down"],
        ["Validate with regression tests", "regression.py + stage 8", "4/4 checks passed after rollback"],
        ["Integrate K8s, CI/CD, Helm, monitoring", "webhooks, Helm actions, Prometheus", "real push → ledger → rollback chain"],
    ],
    widths=[0.28, 0.38, 0.34],
)

# ── 4. Stack ───────────────────────────────────────────────────────────────
slide(
    "Technology stack — where each piece is used",
    "Emphasise that the stack is deliberately cheap: one EC2 instance, k3s, "
    "Postgres on a PVC, and self-hosted monitoring. EKS/ECR/S3 were denied by "
    "the account, so nothing depends on them.",
)
table(
    ["Item", "Where it is used", "Status"],
    [
        ["Docker / images", "API and demo workload built on the node", "verified"],
        ["Kubernetes / k3s", "collection, reproduction, remediation via API", "verified on EC2"],
        ["Python / FastAPI", "9 routers, SQLAlchemy models, background loops", "275 tests"],
        ["GitHub Actions", "CI on every push; 9 jobs", "green"],
        ["Helm", "deployments and rollback_release action", "lint + live rollback"],
        ["Prometheus / Grafana", "metrics, rules, 2 dashboards", "targets/rules/panels proven"],
        ["Alloy / Loki", "log shipping, log-watch incidents", "live incidents + gate"],
        ["Postgres / psycopg", "production database", "suite passes on Postgres"],
    ],
    widths=[0.2, 0.55, 0.25],
)

# ── 5. Architecture ────────────────────────────────────────────────────────
slide(
    "Architecture in one picture",
    "Trace a request: an event arrives at a webhook or a watcher; the incident "
    "is stored in Postgres; the pipeline collects from Kubernetes and reads the "
    "ledger; the console and Grafana read the same Prometheus data with "
    "different scopes.",
)
for x, y, w, h, head, body, col in [
    (0.7, 1.5, 2.8, 1.0, "Ingest", "webhooks · watchers · Loki", ACCENT),
    (4.0, 1.5, 2.8, 1.0, "Store", "Postgres ledger + incidents", OK),
    (7.3, 1.5, 2.8, 1.0, "Investigate", "collect → correlate → capsule", WARN),
    (10.6, 1.5, 2.0, 1.0, "Act", "reproduce → rollback", BAD),
    (2.3, 3.4, 3.6, 1.0, "Console", "scoped panels, alerts, bell", ACCENT),
    (7.2, 3.4, 3.6, 1.0, "Grafana", "operator panels, same PromQL", OK),
    (0.7, 5.2, 11.9, 1.0, "Shared telemetry", "Prometheus · Alertmanager · Alloy · Loki · cm_* metrics", DIM),
]:
    box(s := prs.slides[-1], x, y, w, h, PANEL, col)
    text(s, x + 0.15, y + 0.08, w - 0.3, 0.35, head, 16, col, True)
    text(s, x + 0.15, y + 0.48, w - 0.3, 0.35, body, 12, FG)
text(prs.slides[-1], 3.6, 2.55, 1.0, 0.5, "→", 24, ACCENT, True, align=PP_ALIGN.CENTER)
text(prs.slides[-1], 6.9, 2.55, 1.0, 0.5, "→", 24, ACCENT, True, align=PP_ALIGN.CENTER)
text(prs.slides[-1], 10.2, 2.55, 1.0, 0.5, "→", 24, ACCENT, True, align=PP_ALIGN.CENTER)

# ── 6. Detection ───────────────────────────────────────────────────────────
slide(
    "Four independent detectors — one incident path",
    "All detectors converge on create_incident() and the same 8-stage pipeline. "
    "That is why a client never sees a different workflow depending on how the "
    "fault was noticed.",
)
bullets(
    [
        ("Prometheus rules", "6 rules; HighErrorRate needs >20% 5xx for 2 minutes."),
        ("Alertmanager", "routes only demo services to /webhooks/alertmanager; noise to null."),
        ("Built-in watcher", "probes every project; works with no Prometheus installed."),
        ("Log watcher", "Loki panic/traceback/500 bursts; live proof: 40 lines in 2m."),
        ("CI/CD events", "deploy and push webhooks maintain the ledger for correlation."),
    ],
    size=16,
    gap=0.7,
)

# ── 7. Pipeline ────────────────────────────────────────────────────────────
slide(
    "The 8-stage investigation pipeline",
    "Stages are rows in the database, visible in the console timeline. A stage "
    "is never silently skipped: if it cannot run, the reason is written to the "
    "stage detail (for example 'no last-good deployment to restore').",
)
stages = [
    ("1 Trigger", "incident + fingerprint"),
    ("2 Collect", "pods, events, env, metrics"),
    ("3 Correlate", "ledger diff + log signatures"),
    ("4 Hypothesize", "ranked rules, confidence"),
    ("5 Capsule", "sealed, hashed artefacts"),
    ("6 Reproduce", "isolated namespace, replay"),
    ("7 Remediate", "policy-approved action"),
    ("8 Verify", "fresh traffic + regressions"),
]
for i, (head, body) in enumerate(stages):
    x = 0.7 + (i % 4) * 3.15
    y = 1.6 + (i // 4) * 2.0
    box(s := prs.slides[-1], x, y, 2.85, 1.3, PANEL, ACCENT if i < 5 else OK)
    text(s, x + 0.15, y + 0.12, 2.55, 0.35, head, 15, ACCENT if i < 5 else OK, True)
    text(s, x + 0.15, y + 0.55, 2.55, 0.55, body, 12, FG)
text(prs.slides[-1], 0.7, 6.15, 11.9, 0.5, "Live example: code_regression 0.78 → capsule 17 artefacts → reproduced → rollback → verified=true", 14, DIM)

# ── 8. Evidence ────────────────────────────────────────────────────────────
slide(
    "Evidence and causality — not a guess",
    "The change set is a diff of rendered ledger values between the last-good "
    "and current release. The correlator reads pod state, events, metrics and "
    "bounded log-signature counts. Every hypothesis carries capsule paths so a "
    "reviewer can check the reasoning.",
)
bullets(
    [
        ("Ledger", "image tag 1.0.0 → 1.1.0; pull policy and rollout strategy edits."),
        ("Observed", "pods Ready but 82% of replayed requests fail."),
        ("Log signature", "new error pattern after the deploy (Loki, 10m window)."),
        ("Result", "code_regression with confidence 0.78, evidence refs recorded."),
        ("Integrity", "manifest.sha256 recomputed and verified at stage 5."),
    ],
    size=16,
    gap=0.7,
)

# ── 9. Recovery ────────────────────────────────────────────────────────────
slide(
    "Reproduce, recover, then prove it",
    "Reproduction re-applies the captured manifest in a fresh namespace with a "
    "deny-all NetworkPolicy. Remediation is a policy decision, not an LLM "
    "decision. Verification waits so the 1-minute window contains only post-fix "
    "traffic; the absent 5xx numerator is read as 0%, not 'unmeasurable'.",
)
bullets(
    [
        ("Stage 6", "code_regression reproduced in cm-repro-20261118-073538-b00b."),
        ("Stage 7", "policy autonomy=approve → human approves → helm rollback."),
        ("Stage 8", "75 s settle, 1-minute window, 0% error rate."),
        ("Regression", "HTTP checks plus Loki log_absent check; 4/4 passed."),
        ("Final state", "resolved, verified=true, action in the ledger."),
    ],
    size=16,
    gap=0.7,
)

# ── 10. Access control ─────────────────────────────────────────────────────
slide(
    "Projects, identity and server-side scope",
    "A client's access is a ProjectMember row, not a URL parameter. Every read "
    "goes through auth.visible_project_ids. Admin endpoints use require_admin. "
    "A client cannot distinguish 'not mine' from 'does not exist' — both are "
    "404.",
)
table(
    ["Actor", "Project dashboard", "Control plane", "Other project"],
    [
        ["Admin", "200, all projects", "200", "200"],
        ["Invited client", "200, invited only", "403", "404"],
        ["Anonymous", "401", "401", "401"],
    ],
    widths=[0.25, 0.35, 0.2, 0.2],
)

# ── 11. Console screenshot ─────────────────────────────────────────────────
image(
    "dashboards-panels.png",
    "Real console: the admin dashboard with project panels; a client sees only this section.",
    "This is the live production console, not a mock-up. Ten panels mirror the "
    "Grafana client dashboard exactly: requests, error rate, latency, restarts, "
    "memory, replicas, incidents, deploys, pulse and remediations. The topbar "
    "carries the notification bell with its count badge.",
    title="Console: scoped dashboards",
)

# ── 12. Alerts screenshot ──────────────────────────────────────────────────
image(
    "dashboards-with-alerts.png",
    "Alerts and notifications drawer: 4 firing alerts, 7 recent notifications.",
    "Alerts are read from Prometheus and mapped to projects by service/namespace "
    "or project label. Notifications are derived from incidents and their "
    "remediate/verify stages. The client account in the live test saw zero "
    "cluster-level alerts and only its own project's notifications.",
    title="Alerts and notifications",
)

# ── 13. AI screenshot ─────────────────────────────---──────────────────────
image(
    "incident-capsule-ai.png",
    "Incident detail with the sealed capsule and the advisory AI review card.",
    "The capsule tab shows the JSON document and the separately-stored advisory "
    "review. Make the distinction explicit: the rule engine owns fault_class, "
    "the AI only explains and suggests next checks. The Run button appears for "
    "admins only.",
    title="Incident detail, capsule and AI review",
)

# ── 14. Monitoring ─────────────────────────────────────────────────────────
slide(
    "Monitoring: one stack, two audiences",
    "Prometheus is the source of truth for panels and verification. The console "
    "asks ChangeMedic for scoped PromQL; Grafana keeps editable variables for "
    "operators. Both query the same series, so the numbers agree.",
)
bullets(
    [
        ("Prometheus", "6 rules loaded, 3/3 scrape targets up, 330+ cm_* series."),
        ("Grafana", "10 client + 9 admin panels, all returning data."),
        ("Alloy + Loki", "host log tails, 7-day retention, log-watch incidents."),
        ("Script gate", "verify-monitoring.sh checks targets, rules, panels and scoping."),
        ("Metrics", "HTTP, stages, incidents, remediations, pulses, webhooks."),
    ],
    size=16,
    gap=0.7,
)

# ── 15. Production ─────────────────────────────────────────────────────────
slide(
    "Production on AWS: EC2 + k3s, not EKS",
    "The account denies EKS, ECR and S3, so the deployment is a t3.large EC2 "
    "instance with k3s. One script recreates everything; TLS is real Let's "
    "Encrypt on nip.io; Postgres and capsules are on PVCs; nightly pg_dump "
    "goes to a second PVC.",
)
bullets(
    [
        ("redeploy-fast.sh --create", "instance → k3s → images → stack → TLS → smoke test."),
        ("Postgres", "psycopg, Secret URL, suite also runs on Postgres in CI."),
        ("TLS", "cert-manager + Let's Encrypt, console and Grafana hostnames."),
        ("HA", "2 API replicas, PDB, database leases for singleton jobs."),
        ("Hardening", "non-root, read-only rootfs, dropped capabilities, graceful rollout."),
    ],
    size=16,
    gap=0.7,
)

# ── 16. AI ─────────────────────────────────────────────────────────────────
slide(
    "AI: advisory reviewer and offline patch authoring",
    "The local opencode2api bridge runs on the node and is pinned to "
    "hy4-flash-free. The reviewer validates JSON, retries on partial answers "
    "and rotates models on 429. Patch proposals are built in a sandbox with no "
    "kubeconfig, applied with git apply --check, tested, and never deployed by "
    "the model.",
)
bullets(
    [
        ("Live", "POST /incidents/{id}/ai-review → 200 in 7.1 s, model=hy4-flash-free."),
        ("Safe", "input hash cached; unfamiliar labels mapped to unknown."),
        ("Patches", "S5 fee-bug fixture reached status=ready with 7 tests passing."),
        ("Authority", "AI cannot change fault_class, approve or apply anything."),
    ],
    size=16,
    gap=0.8,
)

# ── 17. Shirudo ────────────────────────────────────────────────────────────
slide(
    "Shirudo: what it is and why it is gated",
    "Do not present Shirudo as an installed feature. It is an eBPF platform for "
    "signed, attested runtime micropatches. The EC2 kernel has no signed-loader "
    "ABI and no TPM 2.0, so we implemented the read-only integration and a "
    "scripted software-TPM quickstart, but did not install enforcement.",
)
bullets(
    [
        ("Provides", "signed loaders, upatches, TPM measurement, OTLP telemetry."),
        ("Use case", "containment while a durable CI fix is prepared."),
        ("Integration", "shirudo.statePath mounts attestation JSON into the API."),
        ("Protect card", "upatch names, attestation age, unsigned-load attempts."),
        ("Gated by", "patched kernel + TPM 2.0; Helm rollback stays production action."),
    ],
    size=16,
    gap=0.7,
)

# ── 18. Live proof ─────────────────────────────────────────────────────────
slide(
    "One complete live chain, end to end",
    "This is the strongest slide in the deck. Quote the incident id and the "
    "verification sentence exactly. It shows detection from logs, correlation "
    "from the ledger, real reproduction, real Helm rollback, and a verified "
    "outcome including a log-signature regression check.",
)
table(
    ["Stage", "Observed result"],
    [
        ["Trigger", "logwatch · server_error burst, 40 lines / 2m"],
        ["Classify", "code_regression 0.78 from 4 changed fields + log signature"],
        ["Capsule", "17 artefacts, integrity ok"],
        ["Reproduce", "code_regression reproduced in cm-repro-20261128-105353-cf6a"],
        ["Remediate", "helm rollback checkout-api → revision 1"],
        ["Verify", "0% error rate over 60s, 4/4 regression checks passed"],
        ["Final", "resolved, verified=true"],
    ],
    widths=[0.24, 0.76],
)

# ── 19. Quality evidence ───────────────────────────────────────────────────
slide(
    "How we know it works",
    "Tests run on both SQLite and Postgres because the schema is dialect "
    "neutral. CI caught a real Postgres-only FK violation in a test; it was "
    "fixed. The verification script is the release gate for monitoring.",
)
bullets(
    [
        ("275 tests", "unit + integration, including auth, pipeline, leases, alerts."),
        ("9 CI jobs", "lint, tests, Postgres, helm, capsule gate, 2 image builds."),
        ("verify-monitoring.sh", "targets, rules, series, panels, console scoping."),
        ("Browser", "admin and client views exercised over https, 0 console errors."),
        ("Docs", "P0–P18 in docs/status.md with IDs, timings and outputs."),
    ],
    size=16,
    gap=0.7,
)

# ── 20. Demo ───────────────────────────────────────────────────────────────
slide(
    "How to demonstrate it in 10 minutes",
    "Follow docs/presentation/TEACHER_GUIDE.md for the minute-by-minute script "
    "and exact words. The live instance is running during the presentation; if "
    "it is stopped, start it with the AWS CLI command shown in the guide.",
)
table(
    ["Step", "Action", "Expected observation"],
    [
        ["1", "Sign in as admin, press d", "project + control plane + alerts + baselines + Protect"],
        ["2", "Click bell", "4 alerts, 7 notifications; click one opens its incident"],
        ["3", "Open incident → Capsule", "sealed JSON + advisory AI review card"],
        ["4", "Sign in as client", "own project 200, control plane 403, other project 404"],
        ["5", "./scripts/break.sh s5-code-regression", "new incident within ~30 s"],
        ["6", "Approve & apply", "rollback + verified result with 4/4 checks"],
    ],
    widths=[0.08, 0.42, 0.5],
)

# ── 21. Gaps ───────────────────────────────────────────────────────────────
slide(
    "Honest limitations",
    "Finish with this slide before questions. Stating limits precisely builds "
    "trust and prevents a reviewer from discovering them first.",
)
bullets(
    [
        ("Shirudo", "not installed: needs signed-loader kernel + TPM 2.0."),
        ("HA", "2 replicas but one physical node — one failure domain."),
        ("Address", "nip.io hostname, no purchased DNS name."),
        ("AI", "free-tier bridge can rate-limit; advisory only."),
        ("Storage", "backups on a second PVC, not S3 (IAM denied)."),
    ],
    size=16,
    gap=0.7,
)

# ── 22. Data model ────────────────────────────────────────────────────────
slide(
    "Deep dive: data model",
    "The database is the single source of truth for scope, evidence and recovery "
    "history. Project membership drives every read; the ledger drives "
    "correlation; stage events drive the console timeline and notifications.",
)
table(
    ["Table", "Key columns", "What it answers"],
    [
        ["projects", "id, service, namespace, probe_json, checks_json", "which workload is monitored"],
        ["project_members", "user_id, project_id", "what a client may see"],
        ["deployments", "helm_revision, image_tag, values_json, manifest_yaml", "what changed"],
        ["incidents", "fault_class, confidence, status, capsule_path", "what was concluded"],
        ["stage_events", "stage, name, status, detail, timestamps", "what the pipeline did"],
        ["worker_leases", "name, holder, expires_at", "which replica owns a singleton job"],
        ["ai_reviews", "incident_id, input_hash, output_json", "what the model said"],
        ["audit_logs / commits", "actor, action, sha, message", "who did what and when"],
    ],
    widths=[0.22, 0.45, 0.33], h=5.1, size=11,
)

# ── 23. API surface ────────────────────────────────────────────────────────
slide(
    "Deep dive: API surface",
    "Nine routers, all behind the same session model except webhooks, which are "
    "signature-authenticated. Read endpoints are scoped; writes require CSRF "
    "for browser sessions and admin role where appropriate.",
)
table(
    ["Router", "Representative endpoints", "Purpose"],
    [
        ["health", "/healthz, /readyz, /monitor", "liveness, readiness, watcher status"],
        ["auth", "/login, /logout, /signup, /users, /invites", "sessions and membership"],
        ["webhooks", "/deploy, /alertmanager, /github", "event ingestion"],
        ["projects", "/projects, /{slug}, /check", "registration and wiring checks"],
        ["integrations", "/github, /commits, /agent, /pulse", "developer onboarding"],
        ["incidents", "/{id}, /timeline, /capsule, /report", "evidence and actions"],
        ["dashboards", "/projects/{slug}, /control-plane, /alerts, /notifications", "scoped UI data"],
        ["ai", "/{id}/ai-review GET/POST", "advisory review"],
        ["demo", "/{slug}/break, /heal, /alert, /push, /deploy", "reproducible demo events"],
    ],
    widths=[0.17, 0.46, 0.37], h=5.1, size=10.5,
)

# ── 24. Collect ────────────────────────────────────────────────────────────
slide(
    "Deep dive: stage 2 — what is collected",
    "Collection uses the Kubernetes API through the service account, not a shell "
    "on the node. Env values are sanitised; raw secret values never enter the "
    "capsule. Metrics come from Prometheus when configured, otherwise a bounded "
    "replay against the live service.",
)
bullets(
    [
        ("pods.json", "inventory with node, phase, image, restarts and owner."),
        ("events.json", "Warning events, deduplicated by digest."),
        ("deployment.json", "desired/ready replicas, progression, rollout state."),
        ("config/env.json", "pod env with values redacted."),
        ("metrics/reading.json", "source, window, error rate, request count."),
        ("summary.json", "ready/total pods, waiting reasons, terminated reasons."),
    ], size=14, gap=0.62,
)

# ── 25. Changeset ──────────────────────────────────────────────────────────
slide(
    "Deep dive: the change set algorithm",
    "This is the causal core. build_change_set flattens rendered values, "
    "normalises types, and produces field/before/after edits plus delta minutes "
    "from deployment timestamps. That is where '4 fields changed in 2.6 min' "
    "comes from.",
)
code(r'''last_good values (Helm revision 1) -> image.tag: 1.0.0
current values  (Helm revision 3) -> image.tag: 1.1.0
                                     image.pullPolicy: Never -> IfNotPresent
                                     strategy.maxSurge: 1 -> 0
                                     strategy.maxUnavailable: 0 -> 1

result: 4 field(s) changed in 2.6 min
flags: image_changed, config_changed, resources_changed, probe_changed
capsule: changeset.json''', size=13)

# ── 26. Correlator ─────────────────────────────────────────────────────────
slide(
    "Deep dive: correlation rules",
    "Rules are ordered by specificity and each hypothesis carries the capsule "
    "paths that produced it. This layer is deliberately deterministic; the AI "
    "review is separate and advisory.",
)
table(
    ["Fault class", "Triggering evidence", "Confidence"],
    [
        ["image_pull", "ImagePullBackOff / ErrImagePull in waiting reasons", "0.92"],
        ["crash_loop", "CrashLoopBackOff / Error, restarts", "0.88"],
        ["oom_killed", "OOMKilled, memory edits", "0.91"],
        ["readiness_failure", "unready endpoints, probe failures", "0.80"],
        ["code_regression", "pods Ready + 5xx + image tag diff", "0.78"],
        ["code_regression (log)", "new Loki signature after a deploy", "0.62"],
    ], widths=[0.24, 0.55, 0.21], h=4.6, size=11,
)

# ── 27. Capsule ────────────────────────────────────────────────────────────
slide(
    "Deep dive: capsule and integrity",
    "The capsule is a directory per incident. seal() writes manifest.sha256 over "
    "every file; verify() recomputes each hash at stage 5. A broken capsule is "
    "reported, never silently trusted.",
)
code(r'''capsule/
  pods.json  events.json  deployment.json  config/env.json
  metrics/reading.json  logs/signatures.json  logs/index.json
  summary.json  changeset.json  hypotheses.json
  deployment/captured.json  remediation.json  report.md
  manifest.sha256   <sha256>  <path>

verify(): recompute every hash, compare, return (ok, problems)
stage 5 detail: "17 artefact(s), integrity ok"''', size=12.5)

# ── 28. Reproduction ───────────────────────────────────────────────────────
slide(
    "Deep dive: reproduction guardrails",
    "Reproduction is the most dangerous stage, so it is gated on namespace, "
    "manifest completeness, pinned image and a probe. The namespace is deleted "
    "afterwards; a lease prevents two replicas replaying one incident.",
)
bullets(
    [
        ("Namespace", "cm-repro-<incident>, deny-all NetworkPolicy, TTL 30m."),
        ("Manifest", "captured from Helm, re-applied with kind/apiVersion restored."),
        ("Refusal", "outside allowed namespaces, unpinned image, no probe -> skipped."),
        ("Settle", "15 s before reading, so the rollout is not mistaken for the fault."),
        ("Proof", "stage 6 detail names the namespace and reproduced fault class."),
    ], size=14, gap=0.68,
)

# ── 29. Policy ─────────────────────────────────────────────────────────────
slide(
    "Deep dive: policy engine and actions",
    "Policy is data (deploy/policies.yaml), not code. The executor only knows "
    "how; the policy decides whether and at what autonomy. Every action writes "
    "a ledger row, so the next incident diffs against reality.",
)
table(
    ["Fault class", "Action", "Autonomy", "Guardrail"],
    [
        ["image_pull", "revert_image", "auto", "image pinned, namespace allowed"],
        ["crash_loop", "rollback_release", "approve", "last-good revision exists"],
        ["oom_killed", "patch_resources", "approve", "max_memory 512Mi, max_cpu 1"],
        ["readiness_failure", "rollback_release", "approve", "namespace allowed"],
        ["code_regression", "rollback_release", "approve", "manifest captured"],
    ], widths=[0.22, 0.24, 0.18, 0.36], h=4.6, size=11,
)

# ── 30. Verification ───────────────────────────────────────────────────────
slide(
    "Deep dive: why verification is trustworthy",
    "A correct rollback can still look broken if you read a 5-minute window that "
    "contains the old failure. We wait 75 s then read 1 minute. An absent 5xx "
    "numerator means 0%, because the denominator decides whether anything was "
    "measured.",
)
code(r'''settle = 75s (CM_VERIFY_SETTLE_SECONDS)
window = 1m  (CM_VERIFY_WINDOW)
error_rate = sum(rate(5xx[1m])) / clamp_min(sum(rate(all[1m])), 0.001)
  no 5xx series + traffic present -> 0.0
  no traffic                      -> not measured

regression: HTTP status/body checks + optional Loki log_absent (30s)
verdict: "0% error rate over the last 60s (prometheus measurement);
          4/4 regression checks passed"''', size=12.5)

# ── 31. Auth ───────────────────────────────────────────────────────────────
slide(
    "Deep dive: sessions, CSRF and encryption",
    "Only a SHA-256 hash of the random session token is stored; the browser gets "
    "an HttpOnly cookie. State-changing requests echo a per-session CSRF token "
    "from X-CSRF-Token. Bearer tokens are exempt because a browser does not "
    "silently attach them. Stored secrets are encrypted at rest.",
)
bullets(
    [
        ("auth.py", "Actor(id, email, role); require_admin for operator endpoints."),
        ("visible_project_ids", "admin -> all; client -> ProjectMember rows."),
        ("assert_project", "not mine and missing are both 404."),
        ("cookie", "Secure when external_url starts with https://."),
        ("crypto.py", "Fernet key from CM_TOKEN_ENCRYPTION_KEY in a Secret."),
    ], size=14, gap=0.65,
)

# ── 32. Alert routing ──────────────────────────────────────────────────────
slide(
    "Deep dive: alert -> incident -> notification",
    "Alertmanager forwards only demo services to ChangeMedic; Watchdog and etcd "
    "noise go to a receiver literally named null. The console's alert card reads "
    "Prometheus, while notifications are derived from incident and stage rows — "
    "the two views cannot drift apart.",
)
code(r'''PrometheusRule (monitoring ns) -> Alertmanager
  route: service=~'checkout-api|payments-api' -> /webhooks/alertmanager
  everything else -> receiver "null"

create_incident(fingerprint, service, namespace)
  -> incident row -> stage rows -> capsule
  -> notifications: incident / remediate / verify''', size=13)

# ── 33. Panel PromQL ───────────────────────────────────────────────────────
slide(
    "Deep dive: the ten project panels",
    "The console does not embed Grafana. It asks ChangeMedic for the same PromQL, "
    "built from the project row. A client cannot widen scope by editing the hash "
    "or a query parameter, and window/step are bounded.",
)
table(
    ["Panel", "PromQL idea", "Why it matters"],
    [
        ["Requests / status", "sum by(status)(rate(...[1m]))", "5xx climbing while 2xx flat"],
        ["Error rate", "5xx rate / clamp_min(all rate)", "the HighErrorRate series"],
        ["Latency", "histogram_quantile(0.95/0.50, ...)", "slowness without errors"],
        ["Restarts / memory / replicas", "kube-state + cAdvisor", "rollout vs code change"],
        ["Incidents / deploys / pulse / remediations", "increase(cm_*[24h])", "project record"],
    ], widths=[0.26, 0.42, 0.32], h=4.6, size=10.5,
)

# ── 34. Loki ───────────────────────────────────────────────────────────────
slide(
    "Deep dive: Loki log detection",
    "Alloy tails /var/log/pods on the node and relabels namespace, pod and "
    "container from the log path. The watcher queries four fixed signatures in a "
    "2-minute window; raw log lines never enter the capsule, only counts.",
)
code(r'''discovery: local.file_match("/var/log/pods/*/*/*.log")
relabel: namespace, pod, container from __path__
export: loki.write -> http://loki:3100/loki/api/v1/push

watch query:
  sum(count_over_time({namespace="demo"} |= "panic" [2m]))
  signatures: panic, Traceback, status=500, exception
  >= 5 events -> incident logwatch:<project>:<name>''', size=12.5)

# ── 35. Topology ───────────────────────────────────────────────────────────
slide(
    "Deep dive: production topology",
    "Everything runs on one t3.large EC2 instance. Two API replicas share the "
    "Postgres database and PVCs; singleton loops are protected by leases. TLS "
    "terminates at k3s Traefik with cert-manager certificates.",
)
table(
    ["Component", "Where", "Storage / exposure"],
    [
        ["API (2 replicas)", "Deployment changemedic", "Secrets; PVC /data"],
        ["Postgres", "StatefulSet changemedic-postgres", "10Gi PVC; ClusterIP"],
        ["Prometheus + Alertmanager", "monitoring namespace", "PVC; ServiceMonitor"],
        ["Grafana", "monitoring namespace", "own https hostname"],
        ["Alloy + Loki", "observability namespace", "10Gi PVC, 7-day retention"],
        ["opencode2api", "systemd on the node", "node private IP:10181"],
        ["Backups", "CronJob nightly", "20Gi PVC, 14-day retention"],
    ], widths=[0.28, 0.32, 0.4], h=4.8, size=10.5,
)

# ── 36. HA ─────────────────────────────────────────────────────────────────
slide(
    "Deep dive: two replicas without double work",
    "The old code used threading.Lock, which is per-process. With two replicas "
    "that would let both monitors open incidents. Database leases are atomic rows "
    "with expiry; the holder renews each interval and releases on shutdown.",
)
code(r'''INSERT INTO worker_leases (name, holder, expires_at)
VALUES (:name, :holder, :expires)
ON CONFLICT (name) DO UPDATE SET holder=excluded.holder,
  expires_at=excluded.expires_at
WHERE worker_leases.expires_at <= :now

leases: monitor | logwatch | reproduction | remediation
live proof: two Running pods, one holder per singleton lease''', size=12.5)

# ── 37. AI contract ────────────────────────────────────────────────────────
slide(
    "Deep dive: AI provider contract and safety",
    "The provider interface has FixedProvider for tests and HTTPProvider for any "
    "OpenAI-compatible endpoint. Output is validated against five fields; partial "
    "answers are retried with a reminder; 429s back off and rotate models.",
)
code(r'''POST /incidents/{id}/ai-review (admin only)
context: incident + stage details + 2 ledger diffs + capsule file list
prompt: return ONLY {summary, fault_class, confidence, next_checks, risk}
validate: summary >= 20 chars, >= 1 next_check, risk in low/medium/high
cache: sha256(exact input); unfamiliar fault_class -> "unknown"
model: hy4-flash-free, fallbacks beam-free,big-pickle, max 6000 chars''', size=12.5)

# ── 38. Patch authoring ────────────────────────────────────────────────────
slide(
    "Deep dive: offline patch authoring",
    "The patch worker has no kubeconfig and no cloud credentials. It validates the "
    "diff for path escapes, applies it in a sandbox copy at the base commit, and "
    "runs the project's tests. Only then is the proposal marked ready.",
)
code(r'''scripts/ai-patch.py <incident> --author http|fixture --buggy
  -> propose(): context -> model -> unified diff
  -> validate_diff(): no '..', no absolute paths, no binary patch
  -> git apply --check in sandbox
  -> pytest tests/ in sandbox
  -> status: ready | rejected + diff_sha256 + test_output

S5 fixture: status=ready, 7 passed, diff_sha256=39f8052c...''', size=12.5)

# ── 39. Shirudo contract ───────────────────────────────────────────────────
slide(
    "Deep dive: Shirudo integration contract",
    "Present this as a future containment path, not installed functionality. "
    "ChangeMedic only reads an operator-written attestation document; it never "
    "signs or loads a upatch. The durable fix is still a commit + CI deploy.",
)
bullets(
    [
        ("Operator", "builds/signs upatch with keys off the target."),
        ("OCI", "signed package pulled by the target."),
        ("Target", "kernel verifies loader; TPM measures the event."),
        ("ChangeMedic", "mounts state.json read-only; Protect card displays it."),
        ("Prerequisite", "signed-loader ABI + TPM 2.0 — not on this EC2 instance."),
    ], size=14, gap=0.68,
)

# ── 40. Test matrix ────────────────────────────────────────────────────────
slide(
    "Deep dive: test matrix",
    "Twenty-seven test files cover the whole pipeline. The same suite runs on "
    "SQLite and on a Postgres service container in CI; the Postgres job caught a "
    "real foreign-key issue that SQLite allowed.",
)
table(
    ["Area", "Test files", "What is proven"],
    [
        ["Pipeline", "test_pipeline, test_capture, test_capsule", "stages, artefacts, integrity"],
        ["Cognition", "test_correlate, test_changeset, test_ai", "rules, diffs, advisory output"],
        ["Recovery", "test_reproduce, test_remediation, test_regression", "guardrails, rollback, verification"],
        ["Security", "test_auth, test_worker_lease", "roles, CSRF, distributed locks"],
        ["Detection", "test_monitor, test_logwatch, test_alerts_notifications", "probes, log bursts, scoping"],
        ["UI data", "test_dashboards, test_phase5", "panels, baselines, Protect, log checks"],
        ["Integrations", "test_integrations, test_ledger, test_projects", "GitHub, ledger, project API"],
    ], widths=[0.2, 0.42, 0.38], h=4.8, size=10.5,
)

# ── 41. Evidence index ─────────────────────────────────────────────────────
slide(
    "Evidence index — where to find every claim",
    "If asked for proof, go straight to these paths. P15–P18 contain the newest "
    "work: telemetry, AI, HA and alerts.",
)
table(
    ["Question", "Document", "Section"],
    [
        ["What does the synopsis require?", "docs/synopsis-coverage.md", "objectives + stack tables"],
        ["What was actually run?", "docs/status.md", "P0–P18 with IDs and outputs"],
        ["What is the exact pipeline?", "docs/architecture.md", "stage diagram"],
        ["What is in the capsule?", "docs/capsule-schema.md", "artefact inventory"],
        ["What scenarios were evaluated?", "docs/evaluation.md", "S1–S5 results"],
        ["What is planned / gated?", "docs/roadmap-ai-observability.md", "phases 0–6"],
        ["How to present?", "docs/presentation/TEACHER_GUIDE.md", "demo script + Q&A"],
    ], widths=[0.32, 0.38, 0.3], h=4.8, size=11,
)

# ── 42. Next ───────────────────────────────────────────────────────────────
slide(
    "If we continued: the next engineering steps",
    "A good closing answer to 'what next?' — precise and bounded, not vague "
    "roadmap language.",
)
bullets(
    [
        ("Second node", "move leases to a shared queue and spread replicas."),
        ("Real DNS + S3", "replace nip.io and the second PVC with Route53 and S3 backups."),
        ("Shirudo target", "provision a patched kernel and TPM 2.0, then attest a upatch."),
        ("Model evaluation", "compare hy4 vs fallbacks on five recorded incidents."),
        ("Log analytics", "add a LogQL query surface to the console for error signatures."),
    ], size=14, gap=0.68,
)

# ── 43. Close ──────────────────────────────────────────────────────────────
slide(
    "Questions — and where to look",
    "Invite the teacher to open any evidence path. Offer the live console first, "
    "then the docs, then the code.",
)
bullets(
    [
        ("Live console", "https://43-205-107-5.nip.io (stopped; start with redeploy-fast.sh)"),
        ("Evidence", "docs/status.md (P0–P18), docs/evaluation.md"),
        ("Coverage", "docs/synopsis-coverage.md, docs/roadmap-ai-observability.md"),
        ("Presentation", "docs/presentation/TEACHER_GUIDE.md + this 43-slide deck"),
        ("Code", "services/changemedic-api/changemedic/, deploy/, scripts/"),
    ], size=14, gap=0.68,
)

prs.save(PPTX)
print(f"wrote {PPTX}")

# PDF export for easy sharing (LibreOffice is available on this workstation).
try:
    subprocess.run(
        ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(HERE), str(PPTX)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=180,
    )
    print(f"wrote {PDF}")
except Exception as exc:  # noqa: BLE001 - PPTX is the primary deliverable
    print(f"PDF export skipped: {exc}")
