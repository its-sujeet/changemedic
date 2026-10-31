# Incident Capsule schema (v1)

A capsule is the unit of evidence. It must be self-contained enough that a
reviewer can re-derive every hypothesis without access to the cluster.

## Directory layout

What is written today (v1, P0-P8). Anything not listed here is design, not
contract: the schema only describes files a code path actually produces.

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
  metrics/                  # stage 2 live traffic measurement (changemedic/metrics.py)
    reading.json            # the whole reading: source, error rate, p95, restarts, detail
    error_rate.json         # cited by the code_regression hypothesis
    p95_latency.json
    restarts.json
    memory_working_set.json
  verify/
    metrics.json            # present when stage 8 re-measured a traffic fault
  logs/
    index.json
    <pod>-<current|previous>.log
```

Not produced, on purpose: `history/` and the `config/*_diff.json` files are in
the wider design but no stage needs them yet (the change set is computed from
rendered values, not from ConfigMap diffs), and `report.html` is unnecessary —
the console renders `report.md` at `GET /`.

`metrics/reading.json` is the important one. `source` is `prometheus`, `probe`
or `unavailable`; when it is `unavailable`, `error_rate` is `null` and no
hypothesis may cite a number. A capsule that says "not measured" is honest; one
that says "0%" because nothing answered is not.

## `capsule.json`

The example below is a real capsule (`inc-20261031-021753-7ed9`), trimmed of
log paths. Fields are only listed once the code writes them.

```jsonc
{
  "capsule_version": 1,
  "incident_id": "inc-20261031-021753-7ed9",
  "created_at": "2026-10-31T02:17:53+00:00",
  "severity": "critical",
  "service": "payments-api",
  "namespace": "demo",

  "trigger": {
    "source": "alertmanager",            // alertmanager | deploy | manual
    "alert": "HighErrorRate",
    "fingerprint": "s5-p7-verify",
    "at": "2026-10-31T02:17:53+00:00"
  },

  "deployments": {                        // the pair the investigation saw
    "last_good": {
      "helm_revision": 22,
      "image": "ghcr.io/its-sujeet/changemedic-payments-api:1.0.0",
      "chart_version": "",
      "values_hash": "6445e4eb...",
      "commit_sha": "",
      "deployed_at": "2026-10-31T02:15:26.976468"
    },
    "current": {
      "helm_revision": 25,
      "image": "ghcr.io/its-sujeet/changemedic-payments-api:1.1.0",
      "values_hash": "9d1f...",
      "commit_sha": "8b6d8f3",
      "deployed_at": "2026-10-31T02:17:40.882144"
    }
  },

  "change_set": {
    "image_changed": true,
    "config_changed": false,
    "resources_changed": false,
    "probe_changed": false,
    "changes": [                          // everything that differs
      { "field": "image.tag", "from": "1.0.0", "to": "1.1.0" },
      { "field": "strategy.rollingUpdate.maxSurge", "from": 1, "to": 0 },
      { "field": "strategy.rollingUpdate.maxUnavailable", "from": 0, "to": 1 }
    ],
    "edited": [ /* the same three: a field present on both sides */ ],
    "added": [],                          // chart defaults being filled in
    "removed": [],
    "change_count": 3,
    "edited_count": 3,
    "resource_edits": [],                 // the subset the oom rule cites
    "delta_minutes": 2.2,
    "last_good_revision": 22,
    "current_revision": 25,
    "commit": "8b6d8f3"
  },

  "evidence": {},                         // reserved; artifacts are the evidence

  "hypotheses": [
    {
      "rank": 1,
      "fault_class": "code_regression",
      "confidence": 0.78,
      "statement": "Pods are Ready but 100% of replayed requests fail; the cluster looks healthy",
      "evidence": [
        "metrics/error_rate.json",
        "summary.json#pods_ready",
        "changeset.json#image_changed"
      ]
    }
  ],

  "metrics": {                            // stage 2 traffic measurement
    "source": "probe",                    // prometheus | probe | unavailable
    "error_rate": 1.0,
    "requests": 20,
    "errors": 20,
    "requests_per_second": null,
    "p95_ms": 55.0,
    "restarts": 0,
    "window_seconds": 0,
    "detail": "replayed 20 request(s) against payments-api/demo/charge",
    "artifact": "metrics/reading.json"
  },

  "reproduction": {
    "status": "confirmed",                // confirmed | not_reproduced | error | blocked | not_attempted
    "confirmed": true,
    "expected_fault_class": "code_regression",
    "observed_fault_class": "code_regression",
    "namespace": "cm-repro-20261031-021753-7ed9",
    "detail": "code_regression reproduced in cm-repro-20261031-021753-7ed9",
    "at": "2026-10-31T02:20:11+00:00",
    "artifact": "reproduction.json"
  },

  "remediation": {                        // summary; remediation.json is the artifact
    "action": "rollback_release",
    "fault_class": "code_regression",
    "reason": "policy autonomy=approve (mode=assist requires a human)",
    "target_revision": 22,
    "status": "applied",                  // proposed | applied | skipped | error
    "detail": "helm rollback payments-api -> revision 22",
    "method": "helm",
    "verified": true,
    "verification": "pods Ready and 0% of 20 replayed request(s) fail (probe measurement)",
    "artifact": "remediation.json"
  },

  "verification": {
    "verified": true,                     // the only field a gate may trust
    "status": "verified",                 // verified | failed | pending
    "at": "2026-10-31T02:23:09+00:00",
    "artifact": "remediation.json"        // verify/metrics.json for a traffic fault
  },

  "integrity": { "algorithm": "sha256", "manifest": "manifest.sha256" }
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
5. **A traffic fault is verified by traffic.** `code_regression` can only be
   confirmed by `verify/metrics.json` showing an error rate under 0.2; stage 8
   refuses to certify it from readiness alone, because readiness was true while
   the requests were failing.
6. **`verification.verified` is the only field a promotion gate may trust.** It
   is set by stage 8 after the fault signature is observed gone (and, when a
   replay spec exists, after the replay passes). `python -m changemedic.gate`
   checks integrity, a fault class, and this flag; `observe` mode never sets it.
