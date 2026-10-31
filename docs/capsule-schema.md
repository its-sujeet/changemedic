# Incident Capsule schema (v1)

A capsule is the unit of evidence. It must be self-contained enough that a
reviewer can re-derive every hypothesis without access to the cluster.

## Directory layout

What is written today (v1, P0-P6). Files marked *later* are the wider design and
are not produced by any code path yet — the schema keeps them out of the
contract until they exist.

```
data/capsules/<incident_id>/
  capsule.json              # the contract below (includes reproduction + verification)
  manifest.sha256           # sha256 of every file except itself
  report.md                 # rendered view of this capsule (changemedic/report.py)
  changeset.json            # computed delta: last-good vs current values
  events.json               # event digest with warning flags
  pods.json                 # pod inventory: phase, ready, restarts, reasons
  deployment.json           # deployment/rollout state
  summary.json              # rolled-up counts the correlator consumes
  hypotheses.json           # ranked hypotheses with evidence refs
  reproduction.json         # stage 6 outcome: expected vs observed fault class
  remediation.json          # stage 7-8: plan, action, verification
  config/
    env.json                # redacted environment of the first pod
  logs/
    index.json
    <pod>-<current|previous>.log
```

Not yet produced: `history/`, `metrics/`, `config/configmap_diff.json`,
`config/resources_diff.json`, `report.html` — Prometheus and ConfigMap
collection are P7, and the HTML view is a rendering of `report.md`.

## `capsule.json`

```jsonc
{
  "capsule_version": 1,
  "incident_id": "inc-20261028-101502-a1b2",
  "created_at": "2026-10-28T10:15:22Z",
  "severity": "critical",
  "service": "payments-api",
  "namespace": "demo",

  "trigger": {
    "source": "alertmanager",          // alertmanager | deploy | manual
    "alert": "PaymentsApiDown",
    "fingerprint": "3f9c...",
    "at": "2026-10-28T10:15:02Z"
  },

  "deployments": {
    "last_good": {
      "helm_revision": 7,
      "image": "ghcr.io/its-sujeet/changemedic-payments-api@sha256:aaa",
      "chart_version": "0.1.0",
      "values_hash": "9d1f...",
      "commit_sha": "9f2c1de",
      "deployed_at": "2026-10-28T09:41:00Z"
    },
    "current": {
      "helm_revision": 8,
      "image": "ghcr.io/its-sujeet/changemedic-payments-api:1.1.0",
      "chart_version": "0.1.0",
      "values_hash": "4b77...",
      "commit_sha": "41ab77f",
      "deployed_at": "2026-10-28T10:10:40Z"
    },
    "delta_minutes": 4.4
  },

  "change_set": {
    "image_changed": true,
    "config_changed": false,
    "resources_changed": false,
    "probe_changed": false,
    "changes": [
      { "field": "image.tag", "from": "1.0.0", "to": "1.1.0" }
    ]
  },

  "evidence": {
    "logs": [
      { "pod": "payments-api-6d9f-abcde", "path": "logs/payments-api-6d9f-abcde-current.log", "lines": 812 }
    ],
    "events": "events.json",
    "metrics": {
      "error_rate": "metrics/error_rate.json",
      "p95_latency": "metrics/p95_latency.json",
      "restarts": "metrics/restarts.json",
      "memory_working_set": "metrics/memory_working_set.json"
    },
    "config": {
      "env_diff": "config/env_diff.json",
      "configmap_diff": "config/configmap_diff.json",
      "resources_diff": "config/resources_diff.json"
    },
    "history": { "rollout": "history/rollout.json", "helm": "history/helm.json" }
  },

  "hypotheses": [
    {
      "rank": 1,
      "fault_class": "code_regression",
      "confidence": 0.78,
      "statement": "Revision 8 changed only the image; pods are Ready but /charge returns 5xx at 62%",
      "evidence": [
        "changeset.json#changes[0]",
        "logs/payments-api-6d9f-abcde-current.log:634",
        "metrics/error_rate.json#window_post_deploy"
      ]
    }
  ],

  "reproduction": {
    "status": "reproduced",            // not_attempted | reproduced | not_reproduced | error
    "namespace": "cm-repro-inc-20261028-101502-a1b2",
    "scenario": "s5-code-regression",
    "duration_s": 84,
    "attempts": 1,
    "replay": "repro/replay.json",
    "assertions": [
      { "name": "error_rate_above_20pct", "expected": true, "actual": true, "pass": true }
    ]
  },

  "verification": {
    "fix": {
      "action": "rollback_release",
      "autonomy": "approve",           // auto | approve
      "approved_by": "operator",
      "target_revision": 7
    },
    "post_fix": {
      "replay": "verify/replay.json",
      "error_rate": 0.0,
      "regression": { "total": 12, "passed": 12, "failed": 0 }
    },
    "verified": true,
    "reverted_fix": false
  },

  "integrity": {
    "algorithm": "sha256",
    "manifest": "manifest.sha256"
  }
}
```

## Rules

1. **Every hypothesis must cite at least one path inside the capsule.** A
   hypothesis without evidence references is discarded by the correlator.
   `reproduction.json` and `remediation.json` are citable once they exist.
2. **Stage output is append-only; the seal is not.** Stages 6-8 add artifacts
   and then re-seal, because a capsule whose manifest no longer matches its
   files is worse than no capsule: `verify()` fails closed. `capsule.json` is
   patched in place only for the `reproduction` and `verification` summaries,
   and only through `record_reproduction` / `record_remediation`.
3. **`manifest.sha256` covers every file except itself**, one line per file:
   `<sha256>  <relative/path>`. Verification is `sha256sum -c manifest.sha256`.
4. **Secrets never appear in cleartext.** `config/env_diff.json` stores key
   names, value hashes, and a length; keys matching
   `*KEY*|*TOKEN*|*PASSWORD*|*SECRET*|*URL*` are redacted to `"<redacted>"`.
5. **`verification.verified` is the only field a promotion gate may trust.** It
   is set by stage 8 after the fault signature is observed gone (and, when a
   replay spec exists, after the replay passes). `python -m changemedic.gate`
   checks integrity, a fault class, and this flag; `observe` mode never sets it.

## Reproduction and verification blocks

```jsonc
"reproduction": {
  "status": "confirmed",              // confirmed | not_reproduced | error | blocked | not_attempted
  "confirmed": true,
  "expected_fault_class": "oom_killed",
  "observed_fault_class": "oom_killed",
  "namespace": "cm-repro-20261030-200307-8d81",
  "detail": "oom_killed reproduced in cm-repro-...",
  "at": "2026-10-30T19:57:19+00:00",
  "artifact": "reproduction.json"
},
"verification": {
  "verified": true,
  "status": "verified",               // verified | failed | pending
  "at": "2026-10-30T20:00:52+00:00",
  "artifact": "remediation.json"
}
```
