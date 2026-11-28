# Shirudo — runtime mitigation (pre-release, gated)

[shirudo](https://github.com/shirudo-dev/shirudo) is a BSD-2 **eBPF security
platform**, not an AI system. That is exactly why it is useful here: ChangeMedic's
AI can *propose* a patch, but Shirudo is the piece that can make a small, signed,
attested runtime mitigation without waiting for a full image rebuild.

What it provides, from the upstream README:

- signed loaders only — BPF program loads are restricted after boot;
- signed **upatches** (micropatches) pulled from an OCI registry by the target;
- Java agent upatches for application code, verified in userspace;
- TPM-signed measurement of the loaded upatch set (`shirudo attest`);
- `kernel-obs` package for process/network/privilege observability;
- OTLP export of keepalive/telemetry.

## Why this is not installed on the EC2 node yet

Upstream states Shirudo is **pre-release**, and production targets need a Linux
kernel with the **signed-loader ABI plus shirudo's kernel patches, and a TPM 2.0**.
The current EC2 node runs stock Ubuntu 24.04 (no custom kernel, no TPM), so the
honest starting point is the documented local VM quickstart with a software TPM.
No silent downgrade: the production remediation stays Helm rollback until a
patched kernel is available and tested.

## ChangeMedic integration

The API can mount an operator-written attestation document read-only:

```yaml
shirudo:
  statePath: /var/lib/shirudo/state.json   # host path on the node
```

The chart sets `CM_SHIRUDO_STATE_PATH=/etc/changemedic/shirudo/state.json` and
mounts that host file; `protect.posture()` reads it and the admin *Protect* card
shows upatch names, attestation age and unsigned-loader attempts. ChangeMedic
never signs, loads or unloads a upatch.

## Automated quickstart

`quickstart.sh` performs the upstream flow end to end: builds shirudo, fetches
the pinned test kernel, boots a software-TPM VM, signs and loads the harmless
`basic` upatch, attests with a fresh nonce, verifies the evidence, and can export
a state file for ChangeMedic's Protect card:

```bash
./deploy/shirudo/quickstart.sh --export /var/lib/shirudo/state.json
# then, on the EC2 node, mount that file into the API:
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  -f deploy/production/values.yaml --set shirudo.statePath=/var/lib/shirudo/state.json
```

## Prerequisite check

```bash
./scripts/shirudo-preflight.sh
```

It reports kernel version, `/dev/tpm0`, the signed-loader ABI symbol, and whether
a registry is reachable. It does not install anything.

## Integration contract (once a target exists)

| Step | Owner | ChangeMedic integration |
|---|---|---|
| 1. AI authors a candidate upatch/Beefile offline | `scripts/ai-patch.py` | proposal stored with `diff_sha256`, no cluster writes |
| 2. Operator builds and signs the upatch | `shirudo build` / `shirudo genkey` | keys never leave the operator host |
| 3. Signed package pushed to OCI | local registry for dev; ECR if rights are granted | `deploy/production/README.md` notes the IAM limits |
| 4. Target pulls and loads | `shirudo image pull`, `shirudo upatch` | pod logs + OTLP events land in Loki |
| 5. Attestation verified | `shirudo attest` | `shirudo/state.json` written into the capsule and hashed |
| 6. Human approval | existing policy engine | stage 7 records the approved mitigation |
| 7. Verification | stage 8 | 1-minute Prometheus window + regression checks |

Guardrails: no unsigned loader, no auto-signing, no kernel patch without a tested
rollback and a maintenance window. The durable fix is still a commit + CI deploy;
the upatch is containment.
