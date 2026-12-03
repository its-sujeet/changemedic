#!/usr/bin/env python3
"""Generate the INT 334 project report in the prescribed Word format."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

ROOT = Path("/run/media/anon/77397738-25d0-475e-ab13-eb0328d0578e/Int334_project")
OUT = ROOT / "docs" / "report"
OUT.mkdir(parents=True, exist_ok=True)
DOCX = OUT / "ChangeMedic_INT334_Project_Report.docx"
PDF = OUT / "ChangeMedic_INT334_Project_Report.pdf"
TMP = Path("/tmp/opencode/report-build")
TMP.mkdir(parents=True, exist_ok=True)

FONT = "Times New Roman"

# ---------------------------------------------------------------------------
# Content. Blocks: h1, h2, h3, p, bullet, table, code, image, pagebreak
# ---------------------------------------------------------------------------
B: list[tuple] = []

def h1(t): B.append(("h1", t))
def h2(t): B.append(("h2", t))
def h3(t): B.append(("h3", t))
def p(t): B.append(("p", t))
def bullet(t): B.append(("bullet", t))
def table(cap, headers, rows): B.append(("table", cap, headers, rows))
def code(cap, text): B.append(("code", cap, text))

def diagram(cap, key):
    B.append(("diagram", cap, key))

def image(cap, path): B.append(("image", cap, path))
def pagebreak(): B.append(("pagebreak",))


# ---------------------------------------------------------------------------
# Drawn diagrams (real boxes, diamonds and arrows, not monospace text)
# ---------------------------------------------------------------------------
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
SCALE = 2


def _font(size, bold=False):
    path = _FONT_BOLD if bold else _FONT_PATH
    try:
        return ImageFont.truetype(path, int(size * SCALE))
    except OSError:
        return ImageFont.load_default()


def _wrap(draw, text, font, max_width):
    words = text.replace("\\n", " ").split()
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def draw_diagram(path: Path, nodes: list[dict], edges: list[dict], height: int) -> None:
    width = 1000
    img = Image.new("RGB", (width * SCALE, height * SCALE), "white")
    draw = ImageDraw.Draw(img)
    lookup = {n["id"]: n for n in nodes}

    def arrow(start, end, label, color="#34495E"):
        sx, sy = start
        ex, ey = end
        draw.line([sx * SCALE, sy * SCALE, ex * SCALE, ey * SCALE], fill=color, width=3 * SCALE)
        import math
        ang = math.atan2(ey - sy, ex - sx)
        arrow_len = 12
        wing = 0.42
        p1 = (ex - arrow_len * math.cos(ang - wing), ey - arrow_len * math.sin(ang - wing))
        p2 = (ex - arrow_len * math.cos(ang + wing), ey - arrow_len * math.sin(ang + wing))
        draw.polygon([(ex * SCALE, ey * SCALE), (p1[0] * SCALE, p1[1] * SCALE),
                      (p2[0] * SCALE, p2[1] * SCALE)], fill=color)
        if label:
            mx, my = (sx + ex) / 2, (sy + ey) / 2
            f = _font(15, True)
            tw = draw.textlength(label, font=f)
            draw.rounded_rectangle(((mx - tw / 2 - 6) * SCALE, (my - 11) * SCALE,
                                    (mx + tw / 2 + 6) * SCALE, (my + 11) * SCALE),
                                   radius=4 * SCALE, fill="white", outline="#B0BEC5")
            draw.text((mx * SCALE, my * SCALE), label, font=f, fill="#263238", anchor="mm")

    for edge in edges:
        a, b = lookup[edge["a"]], lookup[edge["b"]]
        acx, acy = a["x"], a["y"]
        bcx, bcy = b["x"], b["y"]
        sxoff = edge.get("src_dx", 0)
        bxoff = edge.get("dst_dx", 0)
        acx += sxoff
        bcx += bxoff
        if bcy > acy + 20:
            start = (acx, acy + a["h"] / 2)
            end = (bcx, bcy - b["h"] / 2)
        elif bcy < acy - 20:
            start = (acx, acy - a["h"] / 2)
            end = (bcx, bcy + b["h"] / 2)
        else:
            side = 1 if bcx > acx else -1
            start = (acx + side * a["w"] / 2, acy)
            end = (bcx - side * b["w"] / 2, bcy)
        arrow(start, end, edge.get("label", ""))

    for n in nodes:
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        shape = n.get("shape", "box")
        fill = n.get("fill", "#D9E2F3")
        outline = n.get("outline", "#546E7A")
        box = ((x - w / 2) * SCALE, (y - h / 2) * SCALE,
               (x + w / 2) * SCALE, (y + h / 2) * SCALE)
        if shape == "diamond":
            draw.polygon([(x * SCALE, (y - h / 2) * SCALE), ((x + w / 2) * SCALE, y * SCALE),
                          (x * SCALE, (y + h / 2) * SCALE), ((x - w / 2) * SCALE, y * SCALE)],
                         fill="#FFF3CD", outline=outline, width=2 * SCALE)
        elif shape == "terminal":
            draw.ellipse(box, fill="#C8E6C9", outline=outline, width=2 * SCALE)
        elif shape == "io":
            draw.polygon([((x - w / 2 + 18) * SCALE, (y - h / 2) * SCALE),
                          ((x + w / 2) * SCALE, (y - h / 2) * SCALE),
                          ((x + w / 2 - 18) * SCALE, (y + h / 2) * SCALE),
                          ((x - w / 2) * SCALE, (y + h / 2) * SCALE)],
                         fill=fill, outline=outline, width=2 * SCALE)
        else:
            draw.rounded_rectangle(box, radius=10 * SCALE, fill=fill,
                                   outline=outline, width=2 * SCALE)
        f = _font(n.get("fs", 17), n.get("bold", False))
        lines = _wrap(draw, n["label"], f, w * SCALE - 24)
        line_h = int(21 * SCALE)
        top = y * SCALE - (len(lines) - 1) * line_h / 2
        for i, line in enumerate(lines):
            draw.text((x * SCALE, top + i * line_h), line, font=f,
                      fill=n.get("color") or "#263238", anchor="mm")

    img.save(path)


def N(i, label, x, y, w=240, h=62, shape="box", fill="#D9E2F3", fs=17, bold=False,
      color=None):
    return dict(id=i, label=label, x=x, y=y, w=w, h=h, shape=shape,
                fill=fill, fs=fs, bold=bold, color=color or "#263238")


def E(a, b, label="", src_dx=0, dst_dx=0):
    return dict(a=a, b=b, label=label, src_dx=src_dx, dst_dx=dst_dx)


FIG1_NODES = [
    N("s1", "Prometheus / Alertmanager", 170, 45, 250, 66, "io", "#E3F2FD"),
    N("s2", "GitHub Actions (deploy)", 500, 45, 240, 66, "io", "#E3F2FD"),
    N("s3", "Built-in prober (15 s)", 830, 45, 240, 66, "io", "#E3F2FD"),
    N("ing", "Ingest / webhooks", 500, 165, 280),
    N("led", "Project + deployment ledger", 500, 275, 300),
    N("col", "Collect → Correlate → Capsule", 500, 385, 320),
    N("rep", "Reproduce → Remediate → Verify", 500, 495, 330),
    N("rpt", "Report + promotion gate", 500, 605, 300),
    N("o1", "Console", 170, 730, 220, 60, "terminal", "#C8E6C9"),
    N("o2", "Dashboards + Loki", 500, 730, 240, 60, "terminal", "#C8E6C9"),
    N("o3", "AI decision log", 830, 730, 230, 60, "terminal", "#C8E6C9"),
]
FIG1_EDGES = [E("s1", "ing"), E("s2", "ing"), E("s3", "ing"),
              E("ing", "led"), E("led", "col"), E("col", "rep"), E("rep", "rpt"),
              E("rpt", "o1"), E("rpt", "o2"), E("rpt", "o3")]

FIG2_NODES = [
    N("root", "data/capsules/<incident-id>/", 500, 45, 360, 60, "box",
      "#37474F", fs=17, bold=True, color="#FFFFFF"),
    N("b1", "Collected evidence", 250, 155, 230, 58, "box", "#BBDEFB", bold=True),
    N("b2", "Proof and report", 750, 155, 230, 58, "box", "#BBDEFB", bold=True),
    N("f1", "capsule.json", 130, 260, 190, 50, "file", "#F5F5F5", fs=14),
    N("f2", "summary.json", 370, 260, 190, 50, "file", "#F5F5F5", fs=14),
    N("f3", "events.json", 130, 340, 190, 50, "file", "#F5F5F5", fs=14),
    N("f4", "deployment.json", 370, 340, 190, 50, "file", "#F5F5F5", fs=14),
    N("f5", "environment.json", 130, 420, 190, 50, "file", "#F5F5F5", fs=13),
    N("f6", "changeset.json", 370, 420, 190, 50, "file", "#F5F5F5", fs=14),
    N("f7", "hypotheses.json", 130, 500, 190, 50, "file", "#F5F5F5", fs=14),
    N("f8", "metrics/error_rate.json", 370, 500, 210, 50, "file", "#F5F5F5", fs=13),
    N("f9", "logs/signatures.json", 250, 580, 220, 50, "file", "#F5F5F5", fs=13),
    N("p1", "reproduction.json", 650, 260, 210, 50, "file", "#F5F5F5", fs=14),
    N("p2", "verification.json", 870, 260, 210, 50, "file", "#F5F5F5", fs=14),
    N("p3", "report.md", 650, 350, 210, 50, "file", "#F5F5F5", fs=14),
    N("p4", "manifest.sha256", 870, 350, 210, 50, "file", "#FFF3CD", fs=14),
]
FIG2_EDGES = [E("root", "b1"), E("root", "b2")]
for _n in ("f1", "f3", "f5", "f7"):
    FIG2_EDGES.append(E("b1", _n, src_dx=-55))
for _n in ("f2", "f4", "f6", "f8"):
    FIG2_EDGES.append(E("b1", _n, src_dx=55))
FIG2_EDGES.append(E("b1", "f9"))
FIG2_EDGES.append(E("b2", "p1", src_dx=-55))
FIG2_EDGES.append(E("b2", "p2", src_dx=55))
FIG2_EDGES.append(E("b2", "p3", src_dx=-55))
FIG2_EDGES.append(E("b2", "p4", src_dx=55))

FIG3_NODES = [
    N("t", "Trigger: deploy / alert / 15 s probe", 500, 35, 400, 62, "io", "#E3F2FD"),
    N("d", "Open / deduplicate incident", 500, 135, 350),
    N("c", "Collect: pods, events, logs, env", 500, 235, 370),
    N("diff", "Diff ledger → change set", 300, 335, 280),
    N("ev", "Traffic + pod-state evidence", 700, 335, 280),
    N("q1", "Fault class identified?", 500, 445, 250, 92, "diamond"),
    N("na", "Report: unavailable", 855, 445, 190, 56, "box", "#F5F5F5", fs=14),
    N("hyp", "Rank hypotheses + evidence refs", 500, 560, 370),
    N("repro", "Reproduce in cm-repro namespace", 500, 660, 370),
    N("pol", "Policy decision: autonomy, guardrails", 500, 760, 380),
    N("act", "Execute bounded remediation", 500, 860, 340),
    N("ver", "Verify: re-measure + regression checks", 500, 960, 390),
    N("q2", "Verified?", 500, 1070, 190, 90, "diamond"),
    N("rev", "Revert + log failure", 855, 1070, 200, 56, "box", "#FFEBEE", fs=14),
    N("done", "Resolved + gate open", 500, 1180, 280, 62, "terminal", "#C8E6C9"),
]
FIG3_EDGES = [E("t", "d"), E("d", "c"), E("c", "diff"), E("c", "ev"),
              E("diff", "q1"), E("ev", "q1"), E("q1", "na", "no"), E("q1", "hyp", "yes"),
              E("hyp", "repro"), E("repro", "pol"), E("pol", "act"), E("act", "ver"),
              E("ver", "q2"), E("q2", "rev", "no"), E("q2", "done", "yes")]

FIG4_NODES = [
    N("a0", "Incident flagged", 320, 35, 260, 58, "io", "#E3F2FD"),
    N("a1", "Read project AI policy", 320, 130, 280),
    N("a2", "Enabled?", 320, 235, 190, 88, "diamond"),
    N("a2n", "Log 'blocked'; stop", 790, 235, 220, 58, "box", "#FFEBEE", fs=14),
    N("a3", "Ask model or deterministic fallback", 320, 345, 320),
    N("a4", "Action allowed?", 320, 455, 210, 88, "diamond"),
    N("a4n", "Log 'proposed'", 790, 455, 210, 58, "box", "#FFF3CD", fs=14),
    N("a5", "Namespace + risk ok?", 320, 565, 230, 88, "diamond"),
    N("a5n", "Log 'blocked'", 790, 565, 210, 58, "box", "#FFEBEE", fs=14),
    N("a6", "Auto + tested remediation?", 320, 675, 250, 88, "diamond"),
    N("a6n", "Log 'proposed'; await approval", 800, 675, 250, 58, "box", "#FFF3CD", fs=13),
    N("a7", "Execute tested remediation", 320, 780, 310, 62, "box", "#C8E6C9"),
    N("a8", "Append AIAction + show Last AI run", 320, 875, 340, 62, "terminal", "#C8E6C9"),
]
FIG4_EDGES = [E("a0", "a1"), E("a1", "a2"), E("a2", "a2n", "no"), E("a2", "a3", "yes"),
              E("a3", "a4"), E("a4", "a4n", "no"), E("a4", "a5", "yes"),
              E("a5", "a5n", "no"), E("a5", "a6", "yes"),
              E("a6", "a6n", "no"), E("a6", "a7", "yes"), E("a7", "a8")]

_DIAGRAMS = {
    "Figure 1: ChangeMedic system context": (FIG1_NODES, FIG1_EDGES, 800),
    "Figure 2: Incident Capsule layout": (FIG2_NODES, FIG2_EDGES, 650),
    "Figure 3: Incident investigation and recovery flow": (FIG3_NODES, FIG3_EDGES, 1250),
    "Figure 4: AI agent decision flow": (FIG4_NODES, FIG4_EDGES, 950),
}

# --------------------------------------------------------------------------- Chapter 1
h1("1. INTRODUCTION")
h2("1.1 Overview")
p("ChangeMedic is a DevOps project that converts a Kubernetes incident into a verifiable artifact. "
  "It watches a workload; when the workload breaks, the service collects evidence, correlates the "
  "failure with the most recent deployment change, reproduces the failure in a disposable namespace, "
  "applies a policy-approved fix, and proves the fix with the same test that reproduced the bug. "
  "The result is an Incident Capsule: a sealed directory of evidence with a SHA-256 manifest, "
  "accompanied by a Markdown report that another engineer can check without trusting the tool.")
p("The project was designed as a course project for INT 334 (Project Term July-Dec 2026). It runs "
  "on Kubernetes and was demonstrated both on a local Minikube cluster and on a production Amazon "
  "EC2 instance running k3s. The production installation includes PostgreSQL, TLS, two API replicas, "
  "Grafana, Prometheus and Alertmanager, and an Alloy/Loki log pipeline.")
h2("1.2 Motivation")
p("Existing monitoring tools answer the question 'is it broken?'. They do not answer 'what changed, "
  "can I prove it, and does the fix work?'. In a Kubernetes deployment pipeline the common failure "
  "mode is a rollout that succeeds while the service is functionally broken: pods are Ready, endpoints "
  "exist, restarts are zero, and every dashboard is green, yet the requests fail. The engineer must "
  "then walk a manual path through logs, events, rollout history, metrics and commits while the "
  "evidence is expiring — pods are replaced and events age out.")
p("Two gaps follow from this. First, a diagnosis that cannot be reproduced is a guess. Second, a fix "
  "that is not verified by the same measurement that found the fault is an assertion. ChangeMedic "
  "closes both gaps by making reproduction and verification mandatory stages of the incident pipeline.")
h2("1.3 Objectives")
p("The project set out to achieve the following objectives:")
bullet("Automate incident evidence collection and analysis.")
bullet("Correlate application failures with deployment changes recorded in a deployment ledger.")
bullet("Reproduce selected failures in isolated environments.")
bullet("Validate fixes through automated regression testing.")
bullet("Integrate Kubernetes, CI/CD, Helm and monitoring tools.")
bullet("Provide project-scoped dashboards, alerts and notifications for developers and administrators.")
bullet("Add an AI agent whose permissions are owned by the developer and whose decisions are auditable.")
h2("1.4 Major Contributions")
bullet("A tamper-evident Incident Capsule with a file inventory, hashes and an integrity check at stage 5.")
bullet("A deployment ledger that diffs the rendered values of the failing revision against the last known-good revision, so the system reports the actual change rather than only the symptom.")
bullet("A traffic-replay measurement for the code-regression class, where the cluster is healthy and state-based diagnosis finds nothing.")
bullet("A policy engine in which autonomy, allowed actions, namespaces and maximum risk are data, not code, and a guardrail that only the tested remediation path may execute automatically.")
bullet("Multi-project access control with invite-only signup, server-side sessions, CSRF protection and encryption of stored credentials.")
bullet("A production EC2/k3s deployment with Loki log shipping, scoped dashboards, backups and two API replicas using database-backed leases.")
h2("1.5 Report Organization")
p("Chapter 2 states the problem, rationale and scope. Chapter 3 analyses the product and its "
  "feasibility and records the project plan. Chapter 4 presents the software requirements. Chapter 5 "
  "describes the system design, notations, detailed design, flowcharts and pseudo code. Chapter 6 "
  "covers implementation, the conversion plan, maintenance and the evaluation results. Chapter 7 "
  "describes the project legacy, Chapter 8 gives the source layout and system snapshots, and "
  "Chapter 9 lists the bibliography.")

# --------------------------------------------------------------------------- Chapter 2
pagebreak()
h1("2. PROFILE OF THE PROBLEM. RATIONALE/SCOPE OF THE STUDY (PROBLEM STATEMENT)")
h2("2.1 Problem Statement")
p("A deployment can succeed while the deployed service is broken. In that state the Kubernetes "
  "objects are healthy — pods Running and Ready, restart count zero, endpoints present — but the "
  "business requests fail. An operator who is paged has to reconstruct the sequence of events "
  "manually: which revision went out, what its rendered values were, which pod state changed first, "
  "what the logs say, and whether the change explains the symptom. That reconstruction happens "
  "under time pressure while the evidence is being overwritten by the next rollout.")
p("The second problem is verification. A rollback is commonly declared successful because the pods "
  "become Ready again. For a code regression, readiness was true during the failure as well, so it "
  "cannot certify the fix. Without re-running the measurement that exposed the fault, the incident "
  "is closed on an assertion rather than on evidence.")
h2("2.2 Rationale")
p("The study is motivated by four observations. Deployment changes are the most common cause of "
  "production incidents, and the change set is available in the deployment record if it is kept. "
  "Evidence is scattered across the Kubernetes API, logs and CI systems and expires quickly. A "
  "diagnosis that is not reproduced cannot distinguish correlation from cause. Finally, when several "
  "teams share one installation, the investigation surface must be scoped: a developer should see "
  "their own service and not another team's control plane.")
h2("2.3 Scope of the Study")
bullet("Five fault classes: image_pull, crash_loop, oom_killed, readiness_failure and code_regression.")
bullet("An eight-stage pipeline: trigger, collect, correlate, hypothesize, capsule, reproduce, remediate and verify, report.")
bullet("A project model in which one project is one service in one namespace, with its own probe, policy and optional kubeconfig.")
bullet("Three operating modes: observe (evidence only), assist (propose, wait for approval) and auto (apply policy-approved fixes).")
bullet("Webhook ingestion from CI deployments, Alertmanager alerts and GitHub pushes, plus a built-in 15-second prober.")
bullet("Scoped in-console dashboards, alert and notification panels, Loki log lines and an auditable AI agent.")
h2("2.4 Limitations and Exclusions")
bullet("The AWS identity available for this project denies EKS, ECR and S3 actions; production therefore runs on EC2 with k3s, and images are built on the node and imported into containerd.")
bullet("Reproduction uses a namespace on the same cluster with quota, limit range and a deny-all network policy; a node-level fault such as a full disk or a failing kubelet can escape that blast radius.")
bullet("ChangeMedic restores a known-good revision; it does not author a forward code fix. Direct resource patching exists as a fallback but was not exercised in the live runs.")
bullet("Confidence values in the correlator are rule-specificity constants used for ranking hypotheses, not calibrated probabilities.")
bullet("Shirudo runtime enforcement is integrated read-only; full enforcement depends on a signed-loader kernel and TPM 2.0, which are not present on the target instance.")
bullet("The free-tier AI bridge often returns invalid JSON; the system logs the failure and uses a deterministic rule-based fallback.")

# --------------------------------------------------------------------------- Chapter 3
pagebreak()
h1("3. PROBLEM ANALYSIS")
h2("3.1 Product Definition")
p("ChangeMedic is a self-service incident investigation service. Its primary users are a site "
  "reliability or DevOps engineer who owns the cluster, a developer who owns the failing service, "
  "an administrator who manages access and policy, and an AI agent that reviews incidents under "
  "developer-defined permissions.")
table("Table 1: Product inputs and outputs",
      ["Input", "Source", "Output"],
      [["Deployment event", "CI webhook / Helm", "Deployment ledger row with image digest, chart version, values hash and commit"],
       ["Alert", "Alertmanager / built-in prober", "Deduplicated incident with stage events"],
       ["GitHub push", "Repository webhook", "Commit record and optional workflow_dispatch"],
       ["Investigation request", "Console / API", "Capsule, ranked hypotheses, reproduction verdict, remediation action, verification verdict"],
       ["Policy update", "Project member", "Audited policy row and AI decision log"]])
p("A case is successful when the fault class is detected with cited evidence, the failure is "
  "reproduced in the isolated namespace, the fix is applied under policy, stage 8 observes that the "
  "fault is gone and the regression checks pass, and the promotion gate opens. Every one of those "
  "conditions is stored, not inferred from the final status string.")
h2("3.2 Feasibility Analysis")
h3("3.2.1 Technical feasibility")
p("All required primitives are available: the Kubernetes Python client for collection and replay, "
  "Helm for release rollback, Prometheus for metrics where present, SQLAlchemy for the ledger and "
  "incident state, and FastAPI for the control plane. Technical feasibility was demonstrated by "
  "five end-to-end fault scenarios on a live cluster and by a production deployment on EC2/k3s. The "
  "principal technical risk was the code-regression class, resolved by bounding a 20-request replay "
  "and using the same replay for verification.")
h3("3.2.2 Operational feasibility")
p("The service ships as a Helm chart and needs no Minikube-specific feature. A generated agent "
  "manifest lets a developer install the required PrometheusRule and probe ConfigMap without "
  "operator intervention. The production install adds TLS through cert-manager, PostgreSQL, a 10 Gi "
  "Loki volume with seven-day retention, scheduled backup jobs and two API replicas. A single script, "
  "scripts/redeploy-fast.sh --create, recreates the full stack.")
h3("3.2.3 Economic feasibility")
p("The stack uses open-source components on a single t3.large EC2 instance. There are no licence "
  "costs for the core software. Managed EKS, ECR and S3 were unavailable under the account policy, "
  "so the design deliberately uses EC2, a local container runtime and PostgreSQL rather than paid "
  "managed services.")
h3("3.2.4 Schedule feasibility")
p("The core pipeline (P0-P9) was completed and evaluated within the project term. Follow-on work "
  "(P10-P20) added developer onboarding, scoped dashboards, production hardening, the Loki log "
  "card and the dashboard-level AI trigger. Each increment was committed, tested and deployed so "
  "that the report describes an implemented system rather than a proposal.")
h2("3.3 Project Plan")
table("Table 2: Project phases and status",
      ["Phase", "Deliverable", "Status"],
      [["P0", "Application skeleton, charts, scripts, API, deployment ledger", "Done"],
       ["P1", "Deploy and alert webhooks, deduplication, background investigation", "Done"],
       ["P2", "Collectors and sealed, hashed Incident Capsule", "Done"],
       ["P3", "Change-set correlator, ranked hypotheses, Markdown report", "Done"],
       ["P4", "Reproduction in an isolated namespace", "Done"],
       ["P5", "Policy-driven remediation and verification", "Done"],
       ["P6", "Report endpoint and CI promotion gate", "Done"],
       ["P7", "Metrics and single-file console", "Done"],
       ["P8", "Five-scenario evaluation on a live cluster", "Done"],
       ["P9", "Project registry, per-project probe, policy and kubeconfig", "Done"],
       ["P10", "Developer onboarding: repository, webhook, agent manifest, pulse", "Done"],
       ["P11-P16", "Scoped dashboards, telemetry, baselines, Protect posture", "Done"],
       ["P17-P18", "Production EC2/k3s stack, Postgres, TLS, Loki/Alloy, backups, HA", "Done"],
       ["P19", "AI agent with developer-owned permissions and decision log", "Done"],
       ["P20", "Dashboard AI trigger, Loki card, visibility-before-limit scoping fix", "Done"]])

# --------------------------------------------------------------------------- Chapter 4
pagebreak()
h1("4. SOFTWARE REQUIREMENT ANALYSIS")
h2("4.1 Introduction")
p("This chapter states the requirements that the implementation satisfies. Functional requirements "
  "describe what the system does; non-functional requirements describe how it behaves. Requirements "
  "are traceable to the design and implementation chapters through their identifiers.")
h2("4.2 General Description")
h3("4.2.1 User classes")
bullet("Administrator: manages projects, users, invites, policies and the control-plane view.")
bullet("Client / developer: sees only invited projects, their incidents, alerts, notifications and logs; can run the AI agent within the project policy.")
bullet("AI agent: reads flagged incidents, proposes or executes a bounded remediation according to the project's policy.")
h3("4.2.2 Operating environment")
p("Production runs on k3s v1.37.2 on an EC2 t3.large instance, with PostgreSQL, two API replicas "
  "behind a ClusterIP service, cert-manager for TLS, kube-prometheus-stack, Alloy as a DaemonSet "
  "tailing /var/log/pods, Loki as a single binary on a 10 Gi PVC, and Grafana with provisioned "
  "dashboards. Local development runs on Minikube with SQLite. A project may name its own "
  "kubeconfig, so one installation can watch clusters other than its own.")
h3("4.2.3 Constraints and assumptions")
bullet("Only namespaces in the project's guardrail allowlist may be acted upon.")
bullet("At most one remediation runs at a time; a fix must be verified and is reverted automatically if verification fails.")
bullet("A project without a probe records measurements as unavailable rather than replaying another project's traffic.")
bullet("CI is the only writer of deployment ledger rows; a commit is evidence, not a deploy.")
bullet("Stored GitHub tokens and webhook secrets are encrypted at rest and are never returned by the API.")
h2("4.3 Specific Requirements")
h3("4.3.1 Functional requirements")
table("Table 3: Functional requirements",
      ["ID", "Requirement"],
      [["FR-1", "Ingest deployment events and maintain a per-project ledger with a last-known-good revision."],
       ["FR-2", "Ingest Alertmanager payloads or open incidents from the built-in prober when the error rate reaches the configured threshold."],
       ["FR-3", "Collect pods, events, deployment state, redacted environment and bounded logs into a sealed capsule."],
       ["FR-4", "Diff the current rendered values against the last-good revision and rank fault classes with evidence references."],
       ["FR-5", "Reproduce the captured manifest in a guarded namespace with quota, limit range and deny-all networking."],
       ["FR-6", "Decide a remediation from project policy and execute only allowed bounded actions."],
       ["FR-7", "Verify the fix by re-measuring the fault and replaying the project's regression checks."],
       ["FR-8", "Render a Markdown report from the same capsule and enforce a promotion gate with exit status."],
       ["FR-9", "Support multiple projects with per-project probe, policy, kubeconfig and scoped ledger."],
       ["FR-10", "Provide invite-only signup, role-based access, CSRF protection and an audit log."],
       ["FR-11", "Expose scoped dashboards, alerts, notifications and Loki log lines to the viewer."],
       ["FR-12", "Let a developer configure the AI agent policy, run the agent and inspect its decision log."],
       ["FR-13", "Expose Prometheus counters for HTTP, incidents, stages, remediations, webhooks and probes."],
       ["FR-14", "Provide a console with incident URLs, search, filters and keyboard navigation."]])
h3("4.3.2 Non-functional requirements")
table("Table 4: Non-functional requirements",
      ["ID", "Requirement", "Measure"],
      [["NFR-1", "Evidence integrity", "SHA-256 manifest verified at stage 5; capsule.tar.gz verifies with sha256sum -c"],
       ["NFR-2", "Isolation", "Reproduction namespace has quota, limit range, deny-all policy, label and TTL janitor"],
       ["NFR-3", "Safety", "Namespace allowlist, one remediation at a time, automatic revert on failed verification"],
       ["NFR-4", "Availability", "Two API replicas; database-backed leases replace process-local locks"],
       ["NFR-5", "Performance", "End-to-end response 27-39 s across the five evaluated scenarios"],
       ["NFR-6", "Portability", "No Minikube-specific dependency; helm lint and helm template pass in CI"],
       ["NFR-7", "Observability", "cm_* counters, service monitor, admin and client dashboards, Loki retention 7 days"],
       ["NFR-8", "Security", "HttpOnly sessions, hashed tokens, CSRF on writes, encrypted secrets, 403/404 scope checks"],
       ["NFR-9", "Testability", "289 automated tests; 1.5-spacing Word report with reproducible commands"],
       ["NFR-10", "Maintainability", "Single-file console with no build step; one router per concern"]])
h3("4.3.3 Principal use cases")
table("Table 5: Use cases",
      ["Use case", "Actor", "Flow"],
      [["UC-1 Investigate alert", "Engineer", "Alert arrives → incident opens → stages 2-5 collect and correlate → capsule rendered"],
       ["UC-2 Reproduce", "Engineer", "Runs stage 6 → isolated namespace replays captured manifest → fault signature asserted"],
       ["UC-3 Remediate", "Engineer / AI", "Policy decides action → approval if required → Helm rollback → stage 8 verification"],
       ["UC-4 Onboard developer", "Developer", "Connect repository → install generated agent → watch live pulse"],
       ["UC-5 Run AI agent", "Client", "Set autonomy and allowed actions → run on incident → inspect logged decision"]])
h3("4.3.4 External interfaces")
table("Table 6: Key REST endpoints",
      ["Endpoint", "Method", "Purpose"],
      [["/webhooks/deploy", "POST", "Record a deployment and update the ledger"],
       ["/webhooks/alertmanager", "POST", "Open or deduplicate an incident"],
       ["/webhooks/github", "POST", "Record a push and optionally start a workflow"],
       ["/incidents", "GET / POST", "List visible incidents / create an incident"],
       ["/incidents/{id}/report", "GET", "Render the capsule as Markdown"],
       ["/projects/{slug}/pulse", "GET", "Run one bounded probe reading"],
       ["/projects/{slug}/ai-policy", "GET / PATCH", "Read or update the project's AI policy"],
       ["/incidents/{id}/ai-agent/run", "POST", "Run the AI agent under the project policy"],
       ["/dashboards/projects/{slug}/logs", "GET", "Recent Loki lines for the project"]])

# --------------------------------------------------------------------------- Chapter 5
pagebreak()
h1("5. DESIGN")
h2("5.1 System Design")
p("The design separates ingestion, evidence, decision and proof. Ingestion components normalise "
  "deployments, alerts and pushes into one incident record. Evidence components write a sealed "
  "capsule. The decision component diffs the ledger and ranks hypotheses. The proof components "
  "reproduce the fault, apply the policy-selected fix and verify it with the same replay. The console "
  "and dashboards are read-only views over this state.")
diagram("Figure 1: ChangeMedic system context", "Figure 1: ChangeMedic system context")
table("Table 7: Components and responsibilities",
      ["Component", "Responsibility"],
      [["Ingest routers", "Deployment, Alertmanager and GitHub webhooks with signature checks"],
       ["Projects", "Registry of service/namespace with probe, policy copy and kubeconfig"],
       ["Cluster clients", "One private ApiClient per project to avoid shared global credentials"],
       ["Deployment ledger", "Last known-good revision and change set for correlation"],
       ["Correlator", "Diff current versus last-good rendered values; rank fault classes"],
       ["Capsule store", "Sealed evidence directory with SHA-256 manifest"],
       ["Pipeline", "Eight stage events that survive a restart"],
       ["Reproduction", "Guarded cm-repro-<id> namespace with replay and TTL"],
       ["Remediation", "Policy decision and bounded action with ledger write"],
       ["Verification", "Re-measure the fault and replay the regression suite"],
       ["Console and dashboards", "Project-scoped views of the same state and PromQL"]])
h2("5.2 Design Notations")
p("Data flow is shown as labelled arrows between boxes; a box is a component and an arrow is a call "
  "or a written record. State transitions are shown as a linear sequence of named stages, each with "
  "an input and an output record. The capsule is shown as a directory tree; a file name followed by "
  "a hash means the file is covered by manifest.sha256. Policy is written as key-value rules, where "
  "a rule maps a fault class to an action and an autonomy level. Pseudo code uses conventional "
  "assignments, loops and conditionals; 'assert' denotes a guardrail that stops execution.")
h2("5.3 Detailed Design")
h3("5.3.1 Pipeline state machine")
table("Table 8: Pipeline stages",
      ["Stage", "Name", "Input → output", "Observed time"],
      [["1", "trigger", "Webhook or prober → incident row", "< 1 s"],
       ["2", "collect", "Project selector → pods, events, deployment, env, logs", "5-15 s"],
       ["3", "correlate", "Ledger rows → change set", "< 1 s"],
       ["4", "hypothesize", "Change set + evidence → ranked hypotheses", "< 1 s"],
       ["5", "capsule", "Evidence files → sealed manifest, integrity check", "< 1 s"],
       ["6", "reproduce", "Captured manifest → isolated namespace verdict", "60-180 s"],
       ["7", "remediate_verify", "Policy + action → ledger row and verification verdict", "60-120 s"],
       ["8", "report", "Capsule → Markdown report and gate result", "< 1 s"]])
h3("5.3.2 Project data model")
table("Table 9: Principal records",
      ["Record", "Key fields"],
      [["Project", "id (slug), service, namespace, probe_json, policies_json, kubeconfig"],
       ["Deployment", "project_id, revision, image digest, chart version, values hash, commit, is_last_good"],
       ["Incident", "id, project_id, fault class, confidence, status, capsule_path, verification"],
       ["StageEvent", "incident_id, stage, status, detail, timestamp"],
       ["Policy", "project_id, enabled, autonomy, allowed_actions, allowed_namespaces, max_risk"],
       ["AIAction", "incident_id, action, status, decision JSON, model, reason, created_at"]])
h3("5.3.3 Capsule layout")
diagram("Figure 2: Incident Capsule layout", "Figure 2: Incident Capsule layout")
h3("5.3.4 Access-control matrix")
table("Table 10: Project-scoped access",
      ["Resource", "Administrator", "Client (invited)", "Anonymous"],
      [["Own project and incidents", "Read / write", "Read / write within policy", "401"],
       ["Another project", "Read / write", "404", "401"],
       ["Control-plane dashboard", "200", "403", "401"],
       ["AI policy for own project", "Read / write", "Read / write", "401"],
       ["Webhook endpoints", "Signature-authenticated, no session", "Signature-authenticated, no session", "Signature required"]])
h3("5.3.5 AI agent design")
p("The AI agent is a per-project capability. A project member sets enabled, autonomy "
  "(off/suggest/approve/auto), allowed_actions, allowed_namespaces and max_risk through "
  "GET/PATCH /projects/{slug}/ai-policy. On a run, the engine reads the incident evidence, asks the "
  "configured model for an action, reason, risk and confidence, and then applies the project policy. "
  "Only the tested remediation path may execute automatically; model-written patch text remains a "
  "proposal. Every decision is written to the AI action log with status, action, model, reason and "
  "timestamp, and is visible in the dashboard card and the incident capsule tab.")
h2("5.4 Flowcharts")
diagram("Figure 3: Incident investigation and recovery flow", "Figure 3: Incident investigation and recovery flow")
diagram("Figure 4: AI agent decision flow", "Figure 4: AI agent decision flow")
h2("5.5 Pseudo code")
code("Figure 5: Correlation and verification pseudo code",
     "CORRELATE(incident):\n"
     "  current <- deployment ledger row for incident.revision\n"
     "  good    <- last row marked is_last_good\n"
     "  changes <- diff(rendered_values(current), rendered_values(good))\n"
     "  state   <- collect(pods, events, deployment, redacted env)\n"
     "  if state.image_pull_backoff:  add(image_pull, 0.92, state.evidence)\n"
     "  if state.crash_loop:          add(crash_loop, 0.74, state.evidence)\n"
     "  if state.oom_killed:          add(oom_killed, 0.91, changes + state.evidence)\n"
     "  if state.pods_ready < state.pods_total: add(readiness_failure, 0.71, ...)\n"
     "  if pods_ready and traffic.error_rate > threshold:\n"
     "        add(code_regression, 0.78, traffic + changes)\n"
     "  return rank(added_hypotheses)\n"
     "\n"
     "VERIFY(incident, action):\n"
     "  assert action.namespace in project.guardrails.allowed_namespaces\n"
     "  assert concurrent_remediations == 0\n"
     "  execute(action)                     # helm rollback or manifest fallback\n"
     "  new_reading <- measure(project.probe)  # same measurement as stage 2\n"
     "  checks      <- replay(project.regression_checks)\n"
     "  verified    <- fault_signature_absent(new_reading) and all(checks.passed)\n"
     "  if not verified: revert(action)\n"
     "  write verification.json(verified, new_reading, checks)\n"
     "\n"
     "AI_DECIDE(project, incident):\n"
     "  policy <- project.ai_policy\n"
     "  if not policy.enabled: return log('blocked', 'agent disabled')\n"
     "  decision <- model(evidence) or fallback_rules(fault_class)\n"
     "  if decision.action not in policy.allowed_actions: return log('proposed', ...)\n"
     "  if decision.risk > policy.max_risk: return log('blocked', ...)\n"
     "  if policy.autonomy == 'auto' and decision.action == 'remediate':\n"
     "        return execute_tested_remediation(approved=True)\n"
     "  return log('proposed', 'awaiting human approval')")

# --------------------------------------------------------------------------- Chapter 6
pagebreak()
h1("6. IMPLEMENTATION")
h2("6.1 Implementation of the Project")
h3("6.1.1 Technology stack")
table("Table 11: Technology stack",
      ["Layer", "Technology", "Use"],
      [["API", "Python, FastAPI, SQLAlchemy", "Control plane, routers and persistence"],
       ["Database", "SQLite (local), PostgreSQL (production)", "Ledger, incidents, users, policies, leases"],
       ["Cluster", "Kubernetes API via Python client", "Collection, reproduction and remediation"],
       ["Packaging", "Docker, Helm, containerd", "Two images, two charts, node-local import on EC2"],
       ["CI/CD", "GitHub Actions", "Tests, lint, Helm lint/template, image publish"],
       ["Monitoring", "Prometheus, Alertmanager, Grafana", "Rules, alerts, admin and client dashboards"],
       ["Logging", "Alloy, Loki", "Pod log tailing, retention, console log card"],
       ["Hosting", "AWS EC2 t3.large, k3s, cert-manager", "Production installation with TLS"],
       ["Frontend", "Single static HTML file", "Console with no build step"]])
h3("6.1.2 Repository layout")
table("Table 12: Repository layout",
      ["Path", "Contents"],
      [["services/changemedic-api/", "FastAPI control plane, pipeline, collectors, correlator, routers, static console"],
       ["services/demo-payments-api/", "Faultable demo workload and its frontend"],
       ["deploy/charts/", "Helm charts for ChangeMedic and the demo workload"],
       ["deploy/scenarios/", "Values overlays that seed each fault class"],
       ["deploy/monitoring/", "PrometheusRule set, Grafana dashboards and stack values"],
       ["deploy/production/", "Production values and install scripts"],
       ["scripts/", "Cluster, install, rebuild, demo and verification scripts"],
       ["e2e/", "Traffic replay and scenario assertions"],
       ["tests/", "289 automated tests across API, pipeline, policy, auth and UI behaviour"],
       ["docs/", "Architecture, evaluation, status, demo and this report"]])
h3("6.1.3 Production installation")
p("The production stack was created with scripts/redeploy-fast.sh --create on EC2 instance "
  "i-0e44fbb32a2c4d8da (public address 13.235.56.144). The script fixes the clock skew, installs "
  "k3s, builds and imports both images into containerd, installs the monitoring stack with Alloy and "
  "Loki, creates secrets and applies the ChangeMedic Helm chart with TLS. The console is at "
  "https://13-235-56-144.nip.io, the demo workload at https://demo-13-235-56-144.nip.io/, the "
  "developer portal at /client, and Grafana at https://grafana-13-235-56-144.nip.io.")
code("Figure 6: Reproducible deployment and verification commands",
     "# full stack rebuild\n"
     "scripts/redeploy-fast.sh --create\n"
     "\n"
     "# live fault demo\n"
     "scripts/demo-showcase.sh --prepare\n"
     "scripts/demo-showcase.sh --fault\n"
     "scripts/demo-showcase.sh --client\n"
     "\n"
     "# integrity and promotion gate\n"
     "curl -s https://13-235-56-144.nip.io/incidents/<id>/capsule.tar.gz -o capsule.tar.gz\n"
     "tar xzf capsule.tar.gz && (cd capsule && sha256sum -c manifest.sha256)\n"
     "scripts/gate.sh data/capsules/<id>\n"
     "\n"
     "# automated checks\n"
     ".venv/bin/ruff check .\n"
     ".venv/bin/python -m pytest services")
h3("6.1.4 Demo accounts")
p("For a reproducible demonstration, the following fixed credentials are used in the demo build. "
  "The login forms auto-fill them when CM_DEMO_LOGIN_ENABLED=true, and the /api endpoint exposes "
  "demo_login only in that mode.")
table("Table 13: Demo credentials",
      ["Surface", "Username", "Password"],
      [["ChangeMedic console (admin)", "admin@changemedic.local", "cm-admin-2026"],
       ["Developer portal / client", "showcase-checkout@example.com", "showcase-checkout-123"],
       ["Grafana", "admin", "changemedic-grafana"],
       ["Demo workload", "none (public demo frontend)", "n/a"]])
h2("6.2 Conversion Plan")
p("The conversion from manual triage to automated investigation is incremental and reversible. "
  "Each step can be adopted without changing the ones before it.")
table("Table 14: Conversion steps",
      ["Step", "Action", "Reversal / safety"],
      [["1", "Register a project with service, namespace and probe", "No action is enabled; observation only"],
       ["2", "Connect the repository and install the generated agent manifest", "Token is write-only; manifest can be removed"],
       ["3", "Run in observe mode to collect evidence without fixing", "No remediation is possible in this mode"],
       ["4", "Switch to assist mode so fixes require approval", "Policy file controls autonomy per class"],
       ["5", "Enable the built-in prober or keep Prometheus rules", "Threshold and interval are configurable"],
       ["6", "Enable AI agent per project with developer-owned permissions", "autonomy=off disables it instantly"],
       ["7", "Move database to PostgreSQL and add a second API replica", "Helm values roll back to the previous revision"]])
p("Legacy rows written before projects existed are adopted by adopt_unassigned() when the matching "
  "project is registered, so an upgrade does not make history disappear. A hand-rolled rollback is "
  "reported with status restored, which retires the failed revision instead of leaving it as the "
  "next rollback target.")
h2("6.3 Post-Implementation and Software Maintenance")
bullet("Monitoring: cm_* counters are exposed at /metrics and scraped by Prometheus; the console and Grafana use identical PromQL so the numbers agree.")
bullet("Logs: Alloy tails /var/log/pods and ships to Loki; the console renders the last 30 minutes per project and the log watcher opens incidents on panic or 500 bursts.")
bullet("Backups: scheduled jobs back up PostgreSQL and the capsule store; the production README names the recovery path.")
bullet("Upgrades: helm upgrade with the same values file; the image is built on the node and imported into containerd before a rollout restart.")
bullet("High availability: two API replicas use database-backed leases instead of process-local locks, so a restart does not strand an incident.")
bullet("Known issues: the free-tier AI bridge returns invalid JSON and falls back to deterministic rules; EKS/ECR/S3 are unavailable under the current IAM identity; a node-level fault can escape reproduction isolation.")
bullet("Maintenance command: scripts/redeploy-fast.sh recreates the full EC2/k3s stack from a clean instance.")
h2("6.4 Results and Evaluation")
p("Five fault scenarios were run end to end on a live cluster. Each started from a healthy release, "
  "was reported through the same deploy webhook CI uses, and was closed only when stage 8 observed "
  "the cluster. Every capsule verified and every promotion gate opened.")
table("Table 15: Five-scenario evaluation (2026-10-31)",
      ["Scenario", "Detected class", "Confidence", "Reproduced", "Policy action", "Verified", "Total time"],
      [["S1 bad image tag", "image_pull", "0.92", "confirmed", "revert_image (auto)", "yes", "28 s"],
       ["S2 entrypoint exits 1", "crash_loop", "0.74", "confirmed", "rollback_release (approve)", "yes", "39 s"],
       ["S3 memory limit 32Mi", "oom_killed", "0.91", "confirmed", "patch_resources (approve)", "yes", "33 s"],
       ["S4 missing readiness path", "readiness_failure", "0.71", "confirmed", "rollback_release (approve)", "yes", "27 s"],
       ["S5 fee regression", "code_regression", "0.78", "confirmed", "rollback_release (approve)", "yes", "30 s"]])
p("Production live proof includes incident inc-20261129-165038-1e70 (code_regression 0.78, 16 "
  "artefacts, reproduced, Helm rollback, 0% error rate over 60 seconds, 4/4 regression checks, "
  "resolved and verified=true) and incident inc-20261128-105638-3a56 where the AI agent executed an "
  "approved remediation, rolled checkout-api back to revision 7 and closed the case as verified. "
  "On 2026-12-02 the dashboard-level AI trigger was verified as the client user: the action log grew "
  "from 9 to 10 rows and the card showed 'Last AI run · proposed · review · fallback-rules'. The same "
  "fix corrected incident-list scoping so that /incidents?limit=1 returns the client's own project "
  "incident instead of an empty list. At the time of writing the repository had 289 passing tests, "
  "a clean ruff run and a green CI run.")

# --------------------------------------------------------------------------- Chapter 7
pagebreak()
h1("7. PROJECT LEGACY")
h2("7.1 Deliverables")
bullet("Source code for the control plane and the faultable demo workload, with Helm charts and scenario overlays.")
bullet("A ten-slide presentation with speaker notes, a teacher guide, a live demo plan and console screenshots.")
bullet("Operational documentation: architecture, capsule schema, evaluation, status, demo script, production runbook and this report.")
bullet("Automation scripts for cluster setup, image build, installation, fast rebuild, fault injection and verification.")
bullet("An evidence corpus: sealed capsules for the five evaluated incidents and the production showcase incidents.")
h2("7.2 Reuse and Extension")
p("The project is designed to be extended rather than replaced. A new fault class is a new rule in "
  "the correlator plus an evidence signature; a new remediation is a bounded action behind the same "
  "policy interface; a new team is a new project row with its own probe, policy copy and optional "
  "kubeconfig. The capsule schema is documented so an external tool can consume the evidence, and "
  "the gate is a separate command that a CI pipeline can call on its own.")
h2("7.3 Limitations Carried Forward")
bullet("EKS was not exercised because the account denies the required actions; portability is argued from lint and template checks, not measured there.")
bullet("Confidence values are not calibrated against a labelled dataset and must be read as a ranking.")
bullet("Only one replica and one node were used for the evaluation; the production install has two replicas but no load test was run.")
bullet("The ledger assumes the previous deployment was healthy; two consecutive bad releases could roll back to a bad revision.")
bullet("Runtime enforcement with Shirudo remains read-only until a signed-loader kernel and TPM 2.0 are available.")

# --------------------------------------------------------------------------- Chapter 8
pagebreak()
h1("8. SOURCE CODE (WHERE EVER APPLICABLE) OR SYSTEM SNAPSHOTS")
h2("8.1 Source Code Organization")
table("Table 16: Representative source files",
      ["File", "Role"],
      [["changemedic/pipeline.py", "Stage sequence and stage-event persistence"],
       ["changemedic/changeset.py", "Diff of rendered values against last good"],
       ["changemedic/correlate/engine.py", "Fault-class rules and evidence references"],
       ["changemedic/collectors/capsule.py", "Sealed capsule writer and verifier"],
       ["changemedic/reproduce.py", "Guarded isolated namespace and replay"],
       ["changemedic/remediation.py", "Policy decision, bounded action, revert"],
       ["changemedic/replay.py", "Bounded request replay used by measure, reproduce and verify"],
       ["changemedic/ai_agent.py", "AI decision engine, fallback and auto execution"],
       ["changemedic/logs.py", "Bounded Loki retrieval for the console"],
       ["changemedic/routers/incidents.py", "Incident list and run endpoints with visibility scoping"],
       ["changemedic/static/index.html", "Single-file console with dashboards and AI card"],
       ["scripts/demo-showcase.sh", "Live fault and client-account demonstration"]])
h2("8.2 System Snapshots")
p("The following snapshots are taken from the running installation. They show the scoped dashboards, "
  "the alert and notification panels, and an incident with its capsule and AI decision log.")
image("Figure 7: Scoped dashboards in the ChangeMedic console",
      ROOT / "docs/presentation/screenshots/dashboards-panels.png")
image("Figure 8: Dashboards with alerts and notifications visible",
      ROOT / "docs/presentation/screenshots/dashboards-with-alerts.png")
image("Figure 9: Incident capsule with AI decision log",
      ROOT / "docs/presentation/screenshots/incident-capsule-ai.png")
h2("8.3 Sample Evidence Excerpt")
code("Figure 10: Excerpt from a capsule report",
     "Incident: inc-20261129-165038-1e70\n"
     "fault_class: code_regression        confidence: 0.78\n"
     "change: image.tag 1.0.0 -> 1.1.0    evidence: changeset.json#image_changed\n"
     "traffic: 20 requests, 20 errors     evidence: metrics/error_rate.json\n"
     "pods_ready: 1/1                     evidence: summary.json#pods_ready\n"
     "reproduction: confirmed in cm-repro-inc-20261129-165038-1e70\n"
     "action: rollback_release via helm -> revision 7\n"
     "verification: 0% error rate over 60 s; 4/4 regression checks passed\n"
     "status: resolved    verified: true    gate: open")
h2("8.4 Verification Commands")
code("Figure 11: Commands used to verify the delivered system",
     "git rev-parse --short HEAD                       # c0d888a at submission\n"
     ".venv/bin/ruff check .                           # All checks passed\n"
     ".venv/bin/python -m pytest services             # 289 passed\n"
     "curl -s https://13-235-56-144.nip.io/healthz    # 200\n"
     "gh run view <run-id> --json status,conclusion   # completed success\n"
     "sha256sum -c manifest.sha256                    # capsule integrity")

# --------------------------------------------------------------------------- Chapter 9
pagebreak()
h1("9. BIBLIOGRAPHY")
p("[1] Kubernetes Documentation, 'Deployments', https://kubernetes.io/docs/concepts/workloads/controllers/deployment/")
p("[2] Kubernetes Documentation, 'Resource Quotas' and 'Network Policies', https://kubernetes.io/docs/concepts/policy/")
p("[3] Helm Documentation, 'helm rollback' and chart templating, https://helm.sh/docs/")
p("[4] Prometheus Documentation, 'Alertmanager configuration' and PromQL, https://prometheus.io/docs/")
p("[5] Grafana Documentation, 'Provisioning dashboards', https://grafana.com/docs/grafana/latest/administration/provisioning/")
p("[6] Grafana Loki Documentation, 'Querying logs with LogQL', https://grafana.com/docs/loki/latest/")
p("[7] Grafana Alloy Documentation, 'Kubernetes log collection', https://grafana.com/docs/alloy/latest/")
p("[8] FastAPI Documentation, 'Dependencies, security and background tasks', https://fastapi.tiangolo.com/")
p("[9] SQLAlchemy Documentation, 'ORM session and query API', https://docs.sqlalchemy.org/")
p("[10] k3s Documentation, 'Lightweight Kubernetes', https://k3s.io/")
p("[11] GitHub Actions Documentation, 'workflow_dispatch and repository webhooks', https://docs.github.com/actions")
p("[12] Amazon EC2 Documentation, 'Instance lifecycle: stop and start', https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/")
p("[13] Project source files: docs/architecture.md, docs/evaluation.md, docs/status.md, docs/demo.md and the repository at commit c0d888a.")
h2("9.1 GitHub Repository URLs")
p("The project is published as a public repository. The following URLs locate every part of the work that lives on GitHub.")
table("Table 17: GitHub URLs for the project",
      ["Resource", "URL"],
      [["Main project repository", "https://github.com/its-sujeet/changemedic"],
       ["Repository clone URL", "https://github.com/its-sujeet/changemedic.git"],
       ["Source tree (main branch)", "https://github.com/its-sujeet/changemedic/tree/main"],
       ["Submitted commit c0d888a", "https://github.com/its-sujeet/changemedic/commit/c0d888ac8f90ccb16e6018681f4fc06dc9da1342"],
       ["Commit history", "https://github.com/its-sujeet/changemedic/commits/main"],
       ["GitHub Actions CI runs", "https://github.com/its-sujeet/changemedic/actions"],
       ["Issues", "https://github.com/its-sujeet/changemedic/issues"],
       ["Faultable demo workload repository", "https://github.com/its-sujeet/changemedic-demo-app"],
       ["Demo deployment workflow", "https://github.com/its-sujeet/changemedic-demo-app/actions"],
       ["Shirudo runtime-enforcement reference", "https://github.com/shirudo-dev/shirudo"]])

# ---------------------------------------------------------------------------
# Document helpers
# ---------------------------------------------------------------------------

def set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def set_run_font(run, name=FONT, size=None, bold=None, color=None):
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        rfonts.set(qn("w:" + attr), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = RGBColor(*color)


def add_page_field(paragraph):
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar"); begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText"); instr.set(qn("xml:space"), "preserve"); instr.text = "PAGE"
    separate = OxmlElement("w:fldChar"); separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t"); text.text = "1"
    end = OxmlElement("w:fldChar"); end.set(qn("w:fldCharType"), "end")
    for node in (begin, instr, separate, text, end):
        run._r.append(node)
    set_run_font(run, FONT, 11)


def configure_footer(section, roman=False, start=1, first_blank=False):
    section.footer.is_linked_to_previous = False
    footer = section.footer
    p = footer.paragraphs[0]
    p.text = ""
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_page_field(p)
    sect_pr = section._sectPr
    old = sect_pr.find(qn("w:pgNumType"))
    if old is not None:
        sect_pr.remove(old)
    pg = OxmlElement("w:pgNumType")
    pg.set(qn("w:fmt"), "lowerRoman" if roman else "decimal")
    pg.set(qn("w:start"), str(start))
    sect_pr.append(pg)
    if first_blank:
        section.different_first_page_header_footer = True
        fp = section.first_page_footer
        fp.is_linked_to_previous = False
        fpp = fp.paragraphs[0]
        fpp.text = ""
        fpp.alignment = WD_ALIGN_PARAGRAPH.CENTER


def add_heading(doc, text, level, toc_entries):
    if level == 1:
        par = doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
        par.paragraph_format.space_before = Pt(0)
        par.paragraph_format.space_after = Pt(24)
        par.paragraph_format.line_spacing = 1.0
        par.paragraph_format.keep_with_next = True
        run = par.add_run(text.upper())
        set_run_font(run, FONT, 16, True, (0, 0, 0))
        par.style = doc.styles["Heading 1"]
        toc_entries.append((1, text.upper()))
    elif level == 2:
        par = doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.LEFT
        par.paragraph_format.space_before = Pt(12)
        par.paragraph_format.space_after = Pt(12)
        par.paragraph_format.line_spacing = 1.0
        par.paragraph_format.keep_with_next = True
        run = par.add_run(text)
        set_run_font(run, FONT, 12, True, (0, 0, 0))
        par.style = doc.styles["Heading 2"]
        toc_entries.append((2, text))
    else:
        par = doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.LEFT
        par.paragraph_format.space_before = Pt(6)
        par.paragraph_format.space_after = Pt(6)
        par.paragraph_format.line_spacing = 1.0
        par.paragraph_format.keep_with_next = True
        run = par.add_run(text)
        set_run_font(run, FONT, 12, True, (0, 0, 0))
        par.style = doc.styles["Heading 3"]
        toc_entries.append((3, text))
    return par


def add_body(doc, text, bullet_style=False):
    par = doc.add_paragraph(style="List Bullet" if bullet_style else None)
    par.paragraph_format.line_spacing = 1.5
    par.paragraph_format.space_after = Pt(6)
    run = par.add_run(text)
    set_run_font(run, FONT, 12)
    return par


def add_caption(doc, text):
    par = doc.add_paragraph()
    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    par.paragraph_format.space_before = Pt(4)
    par.paragraph_format.space_after = Pt(4)
    par.paragraph_format.line_spacing = 1.0
    run = par.add_run(text)
    set_run_font(run, FONT, 10)
    return par


def add_table(doc, cap, headers, rows):
    add_caption(doc, cap)
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = True
    hdr = t.rows[0].cells
    for i, head in enumerate(headers):
        hdr[i].text = ""
        par = hdr[i].paragraphs[0]
        par.paragraph_format.line_spacing = 1.0
        run = par.add_run(head)
        set_run_font(run, FONT, 10, True)
        set_cell_shading(hdr[i], "D9E2F3")
        hdr[i].vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    for row in rows:
        cells = t.add_row().cells
        for i, val in enumerate(row):
            cells[i].text = ""
            par = cells[i].paragraphs[0]
            par.paragraph_format.line_spacing = 1.0
            run = par.add_run(str(val))
            set_run_font(run, FONT, 10)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)
    return t


def add_code_figure(doc, cap, text):
    t = doc.add_table(rows=1, cols=1)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = t.cell(0, 0)
    set_cell_shading(cell, "F2F2F2")
    cell.text = ""
    for i, line in enumerate(text.split("\n")):
        par = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
        par.paragraph_format.line_spacing = 1.0
        par.paragraph_format.space_after = Pt(0)
        run = par.add_run(line if line else " ")
        set_run_font(run, "Courier New", 8.5)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)
    add_caption(doc, cap)


def add_image(doc, cap, path):
    par = doc.add_paragraph()
    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = par.add_run()
    run.add_picture(str(path), width=Inches(5.4))
    add_caption(doc, cap)


def add_cover(doc):
    for _ in range(3):
        doc.add_paragraph()
    def line(text, size=14, bold=False, before=0, after=12):
        par = doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
        par.paragraph_format.line_spacing = 1.0
        par.paragraph_format.space_before = Pt(before)
        par.paragraph_format.space_after = Pt(after)
        run = par.add_run(text)
        set_run_font(run, FONT, size, bold)
        return par
    line("PROJECT REPORT", 18, True, after=6)
    line("(Project Term July-Dec 2026)", 12, False, after=36)
    line("CHANGEMEDIC: DEPLOYMENT-AWARE INCIDENT", 16, True, after=2)
    line("INVESTIGATION AND RECOVERY FOR KUBERNETES", 16, True, after=36)
    line("Submitted by", 12, False, after=24)
    line("Sujeet Kumar                    Registration Number : 12303890", 12, False, after=30)
    line("Course Code INT 334", 12, False, after=30)
    line("Under the Guidance of", 12, False, after=24)
    line("Priyanka Gupta, Faculty Mentor", 12, False, after=36)
    line("School of Computer Science and Engineering", 12, True)


def add_toc(doc, toc_entries, pages):
    par = doc.add_paragraph()
    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    par.paragraph_format.space_after = Pt(18)
    run = par.add_run("TABLE OF CONTENTS")
    set_run_font(run, FONT, 16, True, (0, 0, 0))
    par.style = doc.styles["Heading 1"]

    line = doc.add_paragraph()
    line.paragraph_format.line_spacing = 1.5
    r = line.add_run("Table of Contents")
    set_run_font(r, FONT, 12, True)
    line.paragraph_format.tab_stops.add_tab_stop(Inches(5.0), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
    r2 = line.add_run("\t(ii)")
    set_run_font(r2, FONT, 12)

    for level, text in toc_entries:
        par = doc.add_paragraph()
        par.paragraph_format.line_spacing = 1.5
        par.paragraph_format.space_after = Pt(2)
        if level == 2:
            par.paragraph_format.left_indent = Inches(0.25)
        elif level == 3:
            par.paragraph_format.left_indent = Inches(0.5)
        par.paragraph_format.tab_stops.add_tab_stop(Inches(5.0), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
        r = par.add_run(text)
        set_run_font(r, FONT, 12, level <= 2)
        num = pages.get(text, "1")
        if level == 1:
            num = str(num)
        r2 = par.add_run("\t" + str(num))
        set_run_font(r2, FONT, 12)


def build(path: Path, toc_entries, pages=None):
    doc = Document()
    sec = doc.sections[0]
    sec.page_height = Inches(11.69)
    sec.page_width = Inches(8.27)
    sec.top_margin = Inches(1)
    sec.bottom_margin = Inches(1)
    sec.left_margin = Inches(1.5)
    sec.right_margin = Inches(1)

    for style_name in ("Heading 1", "Heading 2", "Heading 3"):
        doc.styles[style_name].font.color.rgb = RGBColor(0, 0, 0)

    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(12)
    normal.paragraph_format.line_spacing = 1.5
    n_rpr = normal.element.get_or_add_rPr()
    n_rfonts = n_rpr.find(qn("w:rFonts"))
    if n_rfonts is None:
        n_rfonts = OxmlElement("w:rFonts")
        n_rpr.append(n_rfonts)
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        n_rfonts.set(qn("w:" + attr), FONT)

    configure_footer(sec, roman=True, start=1, first_blank=True)
    add_cover(doc)
    doc.add_page_break()
    add_toc(doc, toc_entries, pages or {})
    doc.add_page_break()

    body_sec = doc.add_section(WD_SECTION.NEW_PAGE)
    body_sec.page_height = Inches(11.69)
    body_sec.page_width = Inches(8.27)
    body_sec.top_margin = Inches(1)
    body_sec.bottom_margin = Inches(1)
    body_sec.left_margin = Inches(1.5)
    body_sec.right_margin = Inches(1)
    configure_footer(body_sec, roman=False, start=1, first_blank=True)

    pending_break = False
    for block in B:
        kind = block[0]
        if kind == "h1":
            par = add_heading(doc, block[1], 1, [])
            if pending_break:
                par.paragraph_format.page_break_before = True
                pending_break = False
        elif kind == "h2":
            add_heading(doc, block[1], 2, [])
        elif kind == "h3":
            add_heading(doc, block[1], 3, [])
        elif kind == "p":
            add_body(doc, block[1])
        elif kind == "bullet":
            add_body(doc, block[1], True)
        elif kind == "table":
            add_table(doc, block[1], block[2], block[3])
        elif kind == "code":
            add_code_figure(doc, block[1], block[2])
        elif kind == "diagram":
            nodes, edges, height = _DIAGRAMS[block[2]]
            img_path = TMP / ("diagram_" + str(abs(hash(block[2]))) + ".png")
            draw_diagram(img_path, nodes, edges, height)
            par = doc.add_paragraph()
            par.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = par.add_run()
            run.add_picture(str(img_path), width=Inches(5.4))
            add_caption(doc, block[1])
        elif kind == "image":
            add_image(doc, block[1], block[2])
        elif kind == "pagebreak":
            pending_break = True
    doc.save(path)


# Pass 1: collect headings, build a draft, convert to PDF, map headings to pages.
toc_entries: list[tuple] = []
for block in B:
    if block[0] in ("h1", "h2", "h3"):
        toc_entries.append((1 if block[0] == "h1" else 2 if block[0] == "h2" else 3,
                            block[1].upper() if block[0] == "h1" else block[1]))

draft = TMP / "draft.docx"
build(draft, toc_entries)
subprocess.run(["libreoffice", "--headless", "--convert-to", "pdf", "--outdir", str(TMP), str(draft)],
               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
draft_pdf = TMP / "draft.pdf"
text = subprocess.run(["pdftotext", str(draft_pdf), "-"], check=True, capture_output=True, text=True).stdout
pages = text.split("\f")

def norm(s):
    return " ".join(s.split()).lower()

body_start = None
anchor = norm("ChangeMedic is a DevOps project that converts")
for idx, page_text in enumerate(pages):
    if anchor in norm(page_text):
        body_start = idx
        break
if body_start is None:
    body_start = 2

page_map = {}
for _, heading in toc_entries:
    key = norm(heading)
    found = body_start
    for idx in range(body_start, len(pages)):
        if key in norm(pages[idx]):
            found = idx
            break
    # First body page is logically page 1 (its printed number is suppressed).
    page_map[heading] = found - body_start + 1

# Pass 2: final document with accurate TOC page numbers.
build(DOCX, toc_entries, page_map)
subprocess.run(["libreoffice", "--headless", "--convert-to", "pdf", "--outdir", str(OUT), str(DOCX)],
               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("DOCX:", DOCX)
print("PDF:", PDF)
print("Pages:", subprocess.run(["pdfinfo", str(PDF)], capture_output=True, text=True).stdout.split("Pages:")[1].splitlines()[0].strip())
print("TOC entries:", len(toc_entries))
for _, h in toc_entries:
    if h.startswith(("1.", "2.", "3.", "4.", "5.", "6.", "7.", "8.", "9.")) and len(h) < 8:
        print(" ", h, "->", page_map[h])
