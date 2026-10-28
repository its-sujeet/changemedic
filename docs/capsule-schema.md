# Incident Capsule schema (v1)

A capsule is the unit of evidence. It must be self-contained enough that a
reviewer can re-derive every hypothesis without access to the cluster.

## Directory layout

```
data/capsules/<incident_id>/
  capsule.json              # the contract below
  manifest.sha256           # sha256 of every file, relative paths
  report.md
  report.html
  logs/
    <pod>-current.log
    <pod>-previous.log
  events.json
  deployments.json          # last-good vs current, full ledger slice
  changeset.json            # computed delta
  history/
    rollout.json
    helm.json
  metrics/
    error_rate.json
    p95_latency.json
    restarts.json
    memory_working_set.json
  config/
    env_diff.json
    configmap_diff.json
    resources_diff.json
  repro/                    # present only after stage 6
    namespace.json
    install.log
    replay.json
    assertions.json
  verify/
    fix.json
    replay.json
    regression.json
```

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
2. **Artifacts are append-only.** A re-run writes a new capsule version
   (`capsule-2.json`) instead of mutating stage output; the top-level
   `capsule.json` always points at the latest.
3. **`manifest.sha256` covers every file except itself**, one line per file:
   `<sha256>  <relative/path>`. Verification is `sha256sum -c manifest.sha256`.
4. **Secrets never appear in cleartext.** `config/env_diff.json` stores key
   names, value hashes, and a length; keys matching
   `*KEY*|*TOKEN*|*PASSWORD*|*SECRET*|*URL*` are redacted to `"<redacted>"`.
5. **`verification.verified` is the only field a promotion gate may trust.** It
   is set only after a passing replay *and* a passing regression suite, or after
   a documented skip in `observe` mode (which is an automatic fail).
