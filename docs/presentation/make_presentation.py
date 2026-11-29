#!/usr/bin/env python3
"""Generate a 10-slide teacher deck (PPTX + PDF) for ChangeMedic.

Depth lives in the speaker notes, the screenshots folder and docs/status.md;
the slides stay clean and presentation-sized. Run with:

    .venv/bin/python docs/presentation/make_presentation.py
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


def text(slide, x, y, w, h, value, size=16, color=FG, bold=False, font="Calibri", align=PP_ALIGN.LEFT):
    frame = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)).text_frame
    frame.word_wrap = True
    frame.margin_left = Inches(0.04)
    frame.margin_right = Inches(0.04)
    frame.margin_top = Inches(0.02)
    frame.margin_bottom = Inches(0.02)
    frame.vertical_anchor = MSO_ANCHOR.TOP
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
        text(s, 0.6, 0.24, 12, 0.25, kicker.upper(), 10, ACCENT, True)
    text(s, 0.6, 0.5, 12.1, 0.6, title, 27, FG, True)
    text(s, 0.6, 7.16, 12, 0.2, "ChangeMedic · deployment-aware incident investigation and recovery", 9, DIM)
    s.notes_slide.notes_text_frame.text = notes
    return s


def bullets(items, *, x=0.8, y=1.4, w=11.7, size=15, gap=0.66):
    s = prs.slides[-1]
    for i, item in enumerate(items):
        if isinstance(item, tuple):
            head, body = item
        else:
            head, body = "", item
        top = y + i * gap
        text(s, x, top, 0.3, 0.4, "•", size, ACCENT, True)
        if head:
            text(s, x + 0.35, top, 2.9, 0.4, head, size, FG, True)
            text(s, x + 3.2, top, w - 3.2, 0.55, body, size - 1, DIM)
        else:
            text(s, x + 0.35, top, w - 0.35, 0.55, body, size, FG)


def table(headers, rows, *, x=0.6, y=1.4, w=12.1, widths=None, size=11, h=5.0):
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


def code(value, *, x=0.8, y=1.5, w=11.7, h=4.8, size=12):
    return text(prs.slides[-1], x, y, w, h, value, size, FG, font="Consolas")


# ── 1 ──────────────────────────────────────────────────────────────────────
slide(
    "ChangeMedic",
    "Open with the thesis: ChangeMedic turns a Kubernetes deployment into an "
    "auditable incident. It detects a fault, proves it with evidence from the "
    "cluster and the deployment ledger, reproduces it in isolation, executes a "
    "policy-approved recovery, and verifies the fix with fresh traffic. Every "
    "claim in the synopsis is backed by a live run recorded in docs/status.md "
    "(P0–P18). Do not present it as a dashboard: a dashboard shows symptoms; "
    "ChangeMedic answers 'what changed, why, and did the fix work?'. Start by "
    "introducing yourself with the details on the slide: Reg No 12303890, "
    "Name Sujeet Kumar, Roll No 10.",
    kicker="synopsis presentation · live proof",
)
box(prs.slides[-1], 0.8, 1.4, 11.7, 1.7)
text(prs.slides[-1], 1.1, 1.6, 11.1, 0.7, "Deployment-aware incident investigation and recovery", 28, FG, True)
text(prs.slides[-1], 1.1, 2.4, 11.1, 0.4, "Detect → correlate → reproduce → remediate → verify → explain", 17, ACCENT)

# Student identity — deliberately on the first slide for the reviewer.
for x, label, value in [
    (0.8, "Reg No", "12303890"),
    (4.75, "Name", "Sujeet Kumar"),
    (8.7, "Roll No", "10"),
]:
    box(prs.slides[-1], x, 3.35, 3.8, 1.05, PANEL, ACCENT)
    text(prs.slides[-1], x + 0.2, 3.45, 3.4, 0.3, label.upper(), 11, ACCENT, True)
    text(prs.slides[-1], x + 0.2, 3.8, 3.4, 0.45, value, 18, FG, True)

bullets(
    [
        "Runs on EC2 + k3s with Postgres, Prometheus, Grafana, Alloy and Loki.",
        "Console is one static file; no CDN and no build step.",
        "Developer and admin views are scoped from the project row, not the URL.",
    ], y=4.8, size=12.5, gap=0.46,
)

# ── 2 ──────────────────────────────────────────────────────────────────────
slide(
    "Every synopsis objective is implemented and proven",
    "Walk left to right. 'Automate evidence collection' is collectors/k8s.py and "
    "the sealed capsule — live incidents produced 8 to 17 artefacts with "
    "manifest.sha256 verified. 'Correlate' is changeset.py plus "
    "correlate/engine.py: code_regression 0.78 came from four rendered-value "
    "edits. 'Reproduce' is a real cm-repro namespace with a deny-all policy. "
    "'Validate' is stage 8: 75 s settle, 1-minute window, HTTP and Loki checks. "
    "'Integrate' is real GitHub push → ledger → Helm rollback. The full status "
    "legend is in docs/synopsis-coverage.md; nothing is marked verified without "
    "an executed run.",
)
table(
    ["Objective", "Implementation", "Live evidence"],
    [
        ["Automate evidence", "collectors/k8s.py, sealed capsule", "8–17 artefacts, integrity OK"],
        ["Correlate changes", "changeset.py + correlate/engine.py", "code_regression 0.78 from 4 edits"],
        ["Reproduce failures", "cm-repro-<id> + deny-all policy", "stage 6 done, namespace deleted"],
        ["Validate fixes", "regression.py + stage 8", "0% errors, 4/4 checks passed"],
        ["Integrate tooling", "webhooks + Helm + Prometheus", "push → ledger → rollback chain"],
    ], widths=[0.26, 0.38, 0.36], h=4.8,
)

# ── 3 ──────────────────────────────────────────────────────────────────────
slide(
    "Where incidents come from — and where they go",
    "Trace the picture: events arrive from webhooks, the built-in probe watcher "
    "or the Loki log watcher; Prometheus rules reach Alertmanager, which forwards "
    "only demo services to ChangeMedic and sends Watchdog/etcd noise to a "
    "receiver named null. Incidents land in Postgres. The pipeline collects from "
    "Kubernetes and the ledger, then the console and Grafana read the same "
    "Prometheus series with different scopes. Grafana is the operator surface; "
    "the console is the developer surface. Four detectors feed one incident path, "
    "so the workflow never changes depending on how a fault was noticed.",
)
for x, y, w, h, head, body, col in [
    (0.7, 1.5, 2.8, 0.95, "Ingest", "webhooks · watchers · Loki", ACCENT),
    (3.95, 1.5, 2.8, 0.95, "Store", "Postgres ledger + incidents", OK),
    (7.2, 1.5, 2.8, 0.95, "Investigate", "collect → correlate → capsule", WARN),
    (10.45, 1.5, 2.2, 0.95, "Act", "reproduce → rollback", BAD),
    (2.2, 3.0, 4.0, 0.9, "Console", "scoped panels, alerts, bell", ACCENT),
    (7.1, 3.0, 4.0, 0.9, "Grafana", "operator panels, same PromQL", OK),
    (0.7, 4.4, 11.9, 0.85, "Shared telemetry", "Prometheus · Alertmanager · Alloy · Loki · cm_* metrics", DIM),
]:
    s = prs.slides[-1]
    box(s, x, y, w, h, PANEL, col)
    text(s, x + 0.15, y + 0.06, w - 0.3, 0.3, head, 15, col, True)
    text(s, x + 0.15, y + 0.4, w - 0.3, 0.3, body, 11.5, FG)
bullets(
    [
        ("Detectors", "Prometheus rules, built-in probe watcher, Loki log watcher, CI/CD webhooks."),
        ("Dedupe", "fingerprints prevent one outage becoming dozens of incidents."),
    ], y=5.65, size=13, gap=0.5,
)

# ── 4 ──────────────────────────────────────────────────────────────────────
slide(
    "The 8-stage investigation pipeline",
    "These are database rows, not log lines: the console timeline shows each "
    "stage with status, detail and timestamps. A stage that cannot run is marked "
    "skipped with the reason — for example 'no last-good deployment to restore' "
    "or 'no matching rule'. Stage 2 uses the Kubernetes API; stage 3 diffs "
    "rendered ledger values; stage 5 seals the capsule; stage 6 replays the "
    "captured manifest in an isolated namespace; stage 7 applies a policy-approved "
    "action; stage 8 proves the outcome with fresh traffic. The live line at the "
    "bottom is the strongest single result to quote.",
)
stages = [
    ("1 Trigger", "incident + fingerprint"), ("2 Collect", "pods, events, env, metrics"),
    ("3 Correlate", "ledger diff + logs"), ("4 Hypothesize", "rules, confidence"),
    ("5 Capsule", "sealed artefacts"), ("6 Reproduce", "isolated namespace"),
    ("7 Remediate", "policy-approved"), ("8 Verify", "fresh traffic + checks"),
]
for i, (head, body) in enumerate(stages):
    x = 0.7 + (i % 4) * 3.15
    y = 1.45 + (i // 4) * 1.9
    s = prs.slides[-1]
    box(s, x, y, 2.85, 1.2, PANEL, ACCENT if i < 5 else OK)
    text(s, x + 0.15, y + 0.08, 2.55, 0.3, head, 14, ACCENT if i < 5 else OK, True)
    text(s, x + 0.15, y + 0.45, 2.55, 0.5, body, 11.5, FG)
text(prs.slides[-1], 0.8, 5.6, 11.8, 0.8,
     "Live: code_regression 0.78 → 17 artefacts → reproduced → helm rollback → 0% errors, 4/4 checks → verified=true",
     14, DIM)

# ── 5 ──────────────────────────────────────────────────────────────────────
slide(
    "Evidence and causality: how it decides 'why'",
    "The change set is a diff of rendered values between the last-good and "
    "current Helm revisions, not a guess from pod state. It flattens nested "
    "values, normalises types and records field/before/after plus delta minutes. "
    "The capsule stores pods, events, deployment state, redacted env, metrics, "
    "change set, hypotheses, log signatures and remediation records; seal() writes "
    "manifest.sha256 and verify() recomputes every hash. The correlator scores "
    "rules by specificity: ImagePullBackOff gives 0.92, OOMKilled 0.91, code "
    "regression with Ready pods plus 5xx and an image-tag diff gives 0.78, and a "
    "new Loki signature after a deploy adds a second hypothesis at 0.62.",
)
code(r'''last_good (rev 1) -> image.tag: 1.0.0
current   (rev 3) -> image.tag: 1.1.0
                     image.pullPolicy: Never -> IfNotPresent
                     strategy.maxSurge: 1 -> 0
result: 4 fields changed in 2.6 min -> code_regression 0.78

capsule/: pods.json events.json deployment.json config/env.json
          metrics/reading.json logs/signatures.json changeset.json
          hypotheses.json remediation.json manifest.sha256
verify(): recompute every hash -> "17 artefact(s), integrity ok"''', size=12.5)

# ── 6 ──────────────────────────────────────────────────────────────────────
slide(
    "Recovery is guarded, then proven",
    "Reproduction re-applies the captured manifest in cm-repro-<incident> with a "
    "deny-all NetworkPolicy; it refuses namespaces outside guardrails, unpinned "
    "images and projects without a probe. The namespace is deleted afterwards. "
    "Remediation is a policy decision: revert_image is auto, rollback_release and "
    "patch_resources require approval in assist mode. Verification waits 75 s so "
    "the 1-minute window contains only post-fix traffic; an absent 5xx numerator "
    "with traffic present is 0%, not 'unmeasurable'. HTTP regression checks and "
    "Loki log_absent checks then decide the final verdict. The exact live result "
    "is quoted at the bottom.",
)
bullets(
    [
        ("Stage 6", "code_regression reproduced in cm-repro-20261128-105353-cf6a."),
        ("Stage 7", "policy approve → helm rollback checkout-api -> revision 1."),
        ("Stage 8", "75 s settle, 1-minute Prometheus window, 4/4 regression checks."),
    ], y=1.45, size=15, gap=0.62,
)
code(r'''error_rate = sum(rate(5xx[1m])) / clamp_min(sum(rate(all[1m])), 0.001)
no 5xx series + traffic -> 0.0 ;  no traffic -> not measured
verdict: "pods Ready and 0% error rate over the last 60s
          (prometheus measurement); 4/4 regression checks passed"
status: resolved, verified=true''', x=0.9, y=4.2, size=12)

# ── 7 ──────────────────────────────────────────────────────────────────────
slide(
    "Console: scoped surfaces and live notifications",
    "This is the real production console. A developer sees only their project's "
    "ten panels; an admin also sees the control plane, baselines, Protect state "
    "and active alerts. Scope is enforced by auth.visible_project_ids and "
    "auth.assert_project on the server — editing the URL cannot widen it. The "
    "bell reads Prometheus alerts and notifications derived from incident and "
    "stage rows, so the two cannot disagree. Live: admin badge 4 with 7 "
    "notifications; a client invited to one project saw 0 cluster-level alerts "
    "and notifications only for that project. Client results were own project "
    "200, control plane 403, other project 404, anonymous 401.",
)
pic = prs.slides[-1].shapes.add_picture(
    str(SHOTS / "dashboards-with-alerts.png"), Inches(0.5), Inches(1.35), height=Inches(4.3)
)
bullets(
    [
        "Scope — server-side from ProjectMember rows; 404 for 'not mine'.",
        "Panels — same PromQL as Grafana, built from the project row.",
        "Bell — alerts + notifications, n shortcut, click → incident.",
        "AI card — advisory review in the capsule tab, admin-only Run.",
    ], x=8.0, y=1.6, w=4.7, size=12, gap=0.7,
)
text(prs.slides[-1], 0.5, 5.85, 7.5, 0.4, "Real console: admin dashboards with the notification drawer open.", 10, DIM)

# ── 8 ──────────────────────────────────────────────────────────────────────
slide(
    "Monitoring, logs and AI — one evidence plane",
    "Prometheus holds 6 rules and 330+ cm_* series; Alertmanager forwards only "
    "demo services to ChangeMedic. Grafana has 10 client and 9 admin panels, all "
    "returning data. Alloy tails /var/log/pods and ships to Loki with 7-day "
    "retention; the log watcher queries panic, Traceback, status=500 and exception "
    "in a 2-minute window, and a 40-line burst opened a live incident. The AI "
    "reviewer is advisory: hy4-flash-free on the local opencode2api bridge, "
    "validated JSON, input-hash cache, retries and model rotation on 429. It "
    "never changes fault_class and never acts on a cluster. Offline patch "
    "authoring reaches status=ready only after a sandbox git apply and tests.",
)
table(
    ["Layer", "What it provides", "Proof"],
    [
        ["Prometheus / Grafana", "rules, panels, ServiceMonitor", "3/3 targets, 6/6 rules, 19/19 panels"],
        ["Alloy / Loki", "log shipping, 4 fixed signatures", "live logwatch incidents"],
        ["ChangeMedic AI", "advisory review + offline patches", "HTTP 200 in 7.1s, patch 7/7 tests"],
        ["Gate", "verify-monitoring.sh", "monitoring verified"],
    ], widths=[0.24, 0.42, 0.34], h=4.7,
)

# ── 9 ──────────────────────────────────────────────────────────────────────
slide(
    "Production: real AWS, real topology, honest limits",
    "The account denies EKS, ECR and S3, so production is one t3.large EC2 "
    "instance running k3s. One script, redeploy-fast.sh --create, builds the "
    "whole stack: images, Postgres, monitoring, Alloy/Loki, the AI bridge, "
    "Secrets and TLS. Two API replicas share Postgres and PVCs; threading locks "
    "were replaced by database leases so singleton jobs run once. Nightly "
    "pg_dump writes to a second PVC with 14-day retention. The container is "
    "non-root with read-only rootfs and dropped capabilities. Shirudo is "
    "documented but not installed: it needs a signed-loader kernel and TPM 2.0; "
    "Helm rollback remains the production remediation. HA is two replicas on "
    "one physical node, and the hostname is nip.io, not purchased DNS.",
)
bullets(
    [
        ("Infra", "EC2 t3.large + k3s, Postgres 16, cert-manager TLS, nightly backups."),
        ("HA", "2 replicas, PDB minAvailable=1, leases for monitor/logwatch/repro/remediate."),
        ("Safety", "non-root, read-only rootfs, CSRF, encrypted secrets, scoped reads."),
        ("AI bridge", "opencode2api systemd on the node, key in Secret, hy4-flash-free."),
        ("Limits", "no Shirudo enforcement; one node; free-tier model; backups on PVC."),
    ], y=1.5, size=14, gap=0.78,
)

# ── 10 ─────────────────────────────────────────────────────────────────────
slide(
    "Live result, demo path, and questions",
    "Close on the complete chain and then invite questions. The incident id is "
    "inc-20261128-105353-cf6a: a logwatch server_error burst of 40 lines in 2 "
    "minutes, correlated to code_regression 0.78 from four rendered-value edits, "
    "reproduced in cm-repro-20261128-105353-cf6a, remediated by a real helm "
    "rollback, and verified with 0% error rate over 60 seconds and 4/4 regression "
    "checks including the Loki log_absent check. The instance is currently "
    "stopped; start it with aws ec2 start-instances or redeploy-fast.sh. For a "
    "live demo: press d, click the bell, open the capsule tab, then run "
    "./scripts/break.sh s5-code-regression and approve the rollback. Detailed "
    "speaker notes, Q&A and exact commands are in TEACHER_GUIDE.md; every claim "
    "is indexed in docs/status.md P0–P18.",
)
table(
    ["Step", "Observed"],
    [
        ["Detect", "logwatch: 40 server_error lines / 2m"],
        ["Classify", "code_regression 0.78 from 4 edits + log signature"],
        ["Prove", "17 artefact capsule; reproduced in isolated namespace"],
        ["Recover", "helm rollback checkout-api -> revision 1"],
        ["Verify", "0% errors over 60s; 4/4 checks; resolved/verified=true"],
    ], widths=[0.22, 0.78], h=4.6,
)
text(prs.slides[-1], 0.8, 6.25, 11.8, 0.5,
     "Console https://43-205-107-5.nip.io · Grafana https://grafana-43-205-107-5.nip.io · admin@changemedic.local / $(kubectl -n changemedic get secret changemedic-auth -o jsonpath='{.data.admin-password}' | base64 -d)",
     11, DIM)

prs.save(PPTX)
print(f"wrote {PPTX}")

try:
    subprocess.run(
        ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(HERE), str(PPTX)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180,
    )
    print(f"wrote {PDF}")
except Exception as exc:  # noqa: BLE001 - PPTX is the primary deliverable
    print(f"PDF export skipped: {exc}")
