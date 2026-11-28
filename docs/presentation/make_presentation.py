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


def table(headers, rows, *, x=0.6, y=1.45, w=12.1, widths=None, size=11.5):
    s = prs.slides[-1]
    shape = s.shapes.add_table(len(rows) + 1, len(headers), Inches(x), Inches(y), Inches(w), Inches(4.9))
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

# ── 22. Close ──────────────────────────────────────────────────────────────
slide(
    "Questions — and where to look",
    "Invite the teacher to open any evidence path. Offer the live console first, "
    "then the docs, then the code.",
)
bullets(
    [
        ("Live console", "https://43-205-107-5.nip.io"),
        ("Evidence", "docs/status.md (P0–P18), docs/evaluation.md"),
        ("Coverage", "docs/synopsis-coverage.md, docs/roadmap-ai-observability.md"),
        ("Presentation", "docs/presentation/TEACHER_GUIDE.md + this deck"),
        ("Code", "services/changemedic-api/changemedic/, deploy/, scripts/"),
    ],
    size=16,
    gap=0.7,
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
