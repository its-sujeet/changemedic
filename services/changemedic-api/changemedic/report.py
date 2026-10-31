"""Incident report: the capsule, rendered for a human.

The report is a *view* of the capsule, never a second source of truth. Every
statement in it is either quoted from an artifact or computed from one, and each
section names the file it came from, so a reviewer can check the claim.

``render_markdown`` is pure over a capsule directory, which is what lets the CI
gate, the API and the CLI all print the same thing.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .collectors.capsule import MANIFEST_NAME, Capsule


def _read(root: Path, name: str, default: Any = None) -> Any:
    path = root / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return default


def _fmt(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict | list):
        return f"`{json.dumps(value, sort_keys=True)}`"
    return str(value)


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    if not rows:
        return []
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(cell) for cell in row) + " |")
    return lines


def _verdict(capsule: dict[str, Any]) -> str:
    reproduction = capsule.get("reproduction") or {}
    verification = capsule.get("verification") or {}
    fault = capsule.get("hypotheses") or [{}]
    top = fault[0] if fault else {}
    confidence = top.get("confidence")
    parts = [
        f"**{top.get('fault_class') or 'unclassified'}**"
        + (f" (confidence {confidence:.2f})" if isinstance(confidence, float) else "")
    ]
    if reproduction.get("status"):
        parts.append(f"reproduction: {reproduction['status']}")
    parts.append(
        "fix verified"
        if verification.get("verified")
        else f"fix not verified ({verification.get('status', 'unknown')})"
    )
    return " · ".join(parts)


def render_markdown(
    root: Path | str,
    *,
    stages: list[dict[str, Any]] | None = None,
    incident: dict[str, Any] | None = None,
) -> str:
    """Render one capsule as Markdown."""
    root = Path(root)
    capsule = _read(root, "capsule.json", {}) or {}
    summary = _read(root, "summary.json", {}) or {}
    changeset = _read(root, "changeset.json", (capsule.get("change_set") or {})) or {}
    hypotheses = _read(root, "hypotheses.json", (capsule.get("hypotheses") or [])) or []
    reproduction = _read(root, "reproduction.json", {}) or {}
    remediation = _read(root, "remediation.json", {}) or {}
    events = _read(root, "events.json", []) or []
    metrics = _read(root, "metrics/reading.json", {}) or (capsule.get("metrics") or {})

    incident_id = capsule.get("incident_id") or root.name
    service = capsule.get("service", "?")
    namespace = capsule.get("namespace", "?")
    severity = capsule.get("severity", "?")
    status = (incident or {}).get("status", "")

    lines: list[str] = []
    lines.append(f"# Incident {incident_id}")
    lines.append("")
    lines.append(
        f"`{service}` in `{namespace}` · severity **{severity}**"
        + (f" · status **{status}**" if status else "")
    )
    lines.append("")
    lines.append(f"**Verdict:** {_verdict(capsule)}")
    lines.append("")

    trigger = capsule.get("trigger") or {}
    if trigger:
        lines.append(
            f"Triggered by **{trigger.get('source', '?')}**"
            + (f" (`{trigger.get('alert')}`)" if trigger.get("alert") else "")
            + (f" at {trigger.get('at')}" if trigger.get("at") else "")
            + "."
        )
        lines.append("")

    if stages:
        lines.append("## Timeline")
        lines.append("")
        rows = [
            [s.get("stage"), s.get("name"), s.get("status"), (s.get("detail") or "")[:160]]
            for s in sorted(stages, key=lambda s: s.get("stage", 0))
        ]
        lines.extend(_table(["#", "stage", "status", "detail"], rows))
        lines.append("")

    deployments = capsule.get("deployments") or {}
    if deployments:
        lines.append("## Deployments")
        lines.append("")
        rows = []
        for label in ("last_good", "current"):
            entry = deployments.get(label)
            if entry:
                rows.append(
                    [
                        label,
                        entry.get("helm_revision"),
                        entry.get("image"),
                        (entry.get("commit_sha") or "")[:8],
                        str(entry.get("deployed_at") or "")[:19].replace("T", " "),
                    ]
                )
        lines.extend(_table(["", "revision", "image", "commit", "deployed"], rows))
        lines.append("")

    lines.append("## What changed")
    lines.append("")
    if changeset.get("reason"):
        lines.append(f"_{changeset['reason']}_")
        lines.append("")
    edited = changeset.get("edited") or [
        c for c in (changeset.get("changes") or []) if c.get("from") not in (None, "<unset>")
    ]
    rows = [[c.get("field"), c.get("from"), c.get("to")] for c in edited]
    if rows:
        lines.extend(_table(["field", "before", "after"], rows))
    else:
        lines.append("No field-level edits between the last-good and current revision.")
    added = changeset.get("added") or []
    if added:
        lines.append("")
        lines.append(
            f"Also present only in the new revision ({len(added)}): "
            + ", ".join(f"`{c.get('field')}`" for c in added[:8])
            + (" …" if len(added) > 8 else "")
        )
    lines.append("")

    lines.append("## Evidence")
    lines.append("")
    rows = [
        ["pods", summary.get("pods_total"), ""],
        ["pods ready", summary.get("pods_ready"), ""],
        ["restarts", summary.get("restarts_total"), ""],
        ["waiting reasons", ", ".join(summary.get("waiting_reasons") or []), ""],
        ["terminated reasons", ", ".join(summary.get("terminated_reasons") or []), ""],
        ["warning events", len([e for e in events if e.get("warning")]), "events.json"],
        ["logs captured", len(_read(root, "logs/index.json", []) or []), "logs/"],
    ]
    lines.extend(_table(["measure", "value", "source"], rows))
    lines.append("")

    if metrics:
        lines.append("## Live traffic")
        lines.append("")
        rows = [
            ["source", metrics.get("source")],
            [
                "error rate",
                f"{metrics['error_rate']:.1%}" if metrics.get("error_rate") is not None else "not measured",
                "metrics/error_rate.json",
            ],
            [
                "requests",
                metrics.get("requests")
                if metrics.get("requests") is not None
                else metrics.get("requests_per_second"),
                "metrics/error_rate.json",
            ],
            [
                "p95",
                f"{metrics['p95_ms']} ms" if metrics.get("p95_ms") is not None else "—",
                "metrics/p95_latency.json",
            ],
            ["window", f"{metrics.get('window_seconds')}s" if metrics.get("window_seconds") else "one probe", ""],
            ["detail", metrics.get("detail")],
        ]
        lines.extend(_table(["measure", "value", "source"], rows))
        lines.append("")

    lines.append("## Hypotheses")
    lines.append("")
    if not hypotheses:
        lines.append("No rule matched the collected evidence.")
    for h in hypotheses:
        lines.append(
            f"{h.get('rank', '-')}. **{h.get('fault_class')}** "
            f"({h.get('confidence', 0):.2f}) — {h.get('statement', '')}"
        )
        lines.append("")
        for ref in h.get("evidence") or []:
            lines.append(f"   - `{ref}`")
        lines.append("")

    lines.append("## Reproduction")
    lines.append("")
    if reproduction:
        rows = [
            ["status", reproduction.get("status")],
            ["expected", reproduction.get("expected_fault_class")],
            ["observed", reproduction.get("observed_fault_class")],
            ["namespace", reproduction.get("namespace")],
            ["detail", reproduction.get("detail")],
        ]
        lines.extend(_table(["", ""], rows))
        replay = reproduction.get("replay")
        if replay:
            lines.append("")
            lines.append(
                f"Replay: {replay.get('total')} request(s), "
                f"{replay.get('errors')} error(s), "
                f"error rate {replay.get('error_rate')}, p95 {replay.get('p95_ms')} ms."
            )
    else:
        lines.append("Not attempted.")
    lines.append("")

    lines.append("## Remediation")
    lines.append("")
    if remediation:
        plan = remediation.get("plan") or {}
        action = remediation.get("action") or {}
        verification = remediation.get("verification") or {}
        rows = [
            ["action", plan.get("action")],
            ["why it was allowed", plan.get("reason")],
            ["applied", action.get("detail")],
            ["method", action.get("method")],
            ["verified", verification.get("verified")],
            ["verification", verification.get("detail")],
        ]
        lines.extend(_table(["", ""], rows))
    else:
        lines.append("No remediation recorded.")
    lines.append("")

    lines.append("## Evidence integrity")
    lines.append("")
    ok, problems = Capsule(incident_id, root=root.parent).verify()
    files = sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and p.name != MANIFEST_NAME
    )
    lines.append(
        f"`manifest.sha256` covers {len(files)} file(s): "
        + ("**verified**" if ok else f"**FAILED** — {'; '.join(problems)}")
    )
    lines.append("")
    lines.append(f"_Rendered {datetime.now(UTC).isoformat(timespec='seconds')} from `{incident_id}`._")
    lines.append("")
    return "\n".join(lines)


def write_report(root: Path | str, *, stages=None, incident=None) -> Path:
    """Render and persist ``report.md``, then re-seal the capsule."""
    root = Path(root)
    capsule = _read(root, "capsule.json", {}) or {}
    incident_id = capsule.get("incident_id") or root.name
    text = render_markdown(root, stages=stages, incident=incident)
    writer = Capsule(incident_id, root=root.parent)
    path = writer.write_text("report.md", text)
    writer.seal()
    return path
