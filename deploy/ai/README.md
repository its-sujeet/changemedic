# AI bridge on the instance

No SSH tunnel and no workstation dependency: the same `opencode2api` gateway
runs as a systemd service on the EC2 node. ChangeMedic's advisory reviewer talks
to `http://<node-private-ip>:10181/v1` with a local key from a Kubernetes Secret.

| file | what it is |
|---|---|
| `install-bridge.sh` | downloads a checksum-pinned release (amd64/arm64), writes the config, installs the systemd unit, smoke-tests `/v1/models` |
| `opencode2api.config.json` | anonymous OpenCode free lane, `free_only`, WebUI disabled, key injected by the installer |
| `opencode2api.service` | systemd unit, restart always, runs as `ubuntu` |

## Install on the node

```bash
sudo ./deploy/ai/install-bridge.sh
# prints: local key …  and the node's private IP
```

The listener is `0.0.0.0:10181` inside the node so pods can reach it. Port 10181
is **not** in the security group (`22`, `6443`, `80`, `443` only), so it is not
exposed to the internet. The bridge uses OpenCode's anonymous lane: no upstream
key is needed, but free-tier rate limits apply and the available model set can
change. The verified working model on 2026-11-28 was `hy4-flash-free`.

## Wire ChangeMedic

```bash
kubectl -n changemedic create secret generic ai-key \
  --from-literal=key='<printed local key>'

NODE_IP=$(hostname -i)   # on the node
HOST=<new-public-ip>.nip.io
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  -f deploy/production/values.yaml \
  --set ai.enabled=true \
  --set ai.url="http://$NODE_IP:10181/v1" \
  --set ai.existingSecret=ai-key \
  --set ai.model=hy4-flash-free \
  --set ingress.host="$HOST" --set externalUrl="https://$HOST" \
  --wait=false
```

Then open an incident → capsule tab → **Run advisory review**. The response is
schema-validated and stored with a hash of the exact evidence; the rule engine
still owns `fault_class`.

## Verification already done

- The exact config template was started with the pinned v1.5.1 binary: `/v1/models`
  returned 10 free models and a chat completion with `hy4-flash-free` returned
  `PONG`.
- With ChangeMedic pointed at the bridge, `POST /incidents/{id}/ai-review`
  returned HTTP 200 in 4.3 s with a validated review object.
