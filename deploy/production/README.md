# Production install (one node, real TLS, Postgres)

This is the runbook for the deployment on EC2: `i-0df53b6329b83db77`,
`13.127.104.120` (Elastic IP), k3s v1.37 on Ubuntu 24.04, 2 vCPU / 8 GB / 40 GB gp3. No EKS
or ECR permissions are needed — the AWS identity on this account is denied both,
so the install uses k3s and builds the images on the node.

Everything is in `changemedic` except the monitored workload in `demo`.

## Install

```bash
# 1. Node: docker, k3s, and the two images in containerd
sudo apt-get install -y docker.io git jq
curl -sfL https://get.k3s.io | sudo INSTALL_K3S_EXEC="--write-kubeconfig-mode 644" sh -
git clone <this repo> ~/changemedic  # or: git clone /tmp/cm.bundle ~/changemedic
cd ~/changemedic
docker build -t ghcr.io/its-sujeet/changemedic-api:0.1.0 services/changemedic-api
docker build -t ghcr.io/its-sujeet/changemedic-payments-api:1.0.0 services/demo-payments-api
for ref in ghcr.io/its-sujeet/changemedic-api:0.1.0 \
           ghcr.io/its-sujeet/changemedic-payments-api:1.0.0; do
  docker save "$ref" | sudo k3s ctr images import -
done

# 2. From a machine with kubectl + helm and a kubeconfig for the node
kubectl create namespace demo --dry-run=client -o yaml | kubectl apply -f -
helm upgrade --install payments-api deploy/charts/payments-api -n demo \
  --set image.repository=ghcr.io/its-sujeet/changemedic-payments-api \
  --set image.tag=1.0.0 --set image.pullPolicy=Never --wait

export KUBECONFIG=~/.kube/changemedic-prod
./deploy/production/install.sh --host 13-127-104-120.nip.io
```

`install.sh` is idempotent. On the first run it prints the generated admin
password once; after that the credentials only exist in Secrets:

| Secret | keys | use |
|---|---|---|
| `changemedic-auth` | `admin-password`, `token-encryption-key` | login and at-rest encryption of GitHub/webhook secrets |
| `changemedic-db` | `password`, `url` | Postgres container, API `CM_DATABASE_URL`, backup job |

`values.yaml` contains no password. To rotate, replace the Secret and delete the
API pod — `CM_TOKEN_ENCRYPTION_KEY` is only for decrypting stored credentials,
so rotating it means re-entering the GitHub token and webhook secret.

## TLS

cert-manager issues from Let's Encrypt with HTTP-01 through Traefik. `nip.io`
maps `13-127-104-120.nip.io` to the node's public address, so no DNS account was
needed. With a real domain, point its A record at the node and pass
`--host cm.example.com --acme-email you@example.com`. The certificate is
`Certificate/changemedic-tls`; `kubectl -n changemedic describe certificate
changemedic-tls` shows issuance state. `externalUrl` is set to the same https
host, which makes session cookies `Secure` and invite links correct.

Grafana gets its own hostname, `grafana-<host>` (`deploy/production/grafana-ingress.yaml`)
and its own certificate. It is an operator tool with editable dashboard variables
and no per-project tenancy, so it is deliberately not on the console hostname.

## What makes this different from the demo chart

| Concern | Setting |
|---|---|
| Database | Postgres 16 StatefulSet on a 10Gi PVC; API uses `psycopg` through a Secret URL. The full suite also runs against Postgres in CI. |
| Storage | Capsules on a 20Gi PVC; `fsGroup` aligns ownership with uid 10001. |
| Identity | Auth on, bootstrap password from a Secret, invite-only signup, CSRF on writes, `Secure` cookies. |
| Container | Non-root 10001, no capabilities, no privilege escalation, read-only rootfs, RuntimeDefault seccomp, `/tmp` and `/data` as the only writes. |
| Rollout | `terminationGracePeriodSeconds=30` with a 5 s preStop so a webhook is not handed to a dying pod. One replica on purpose: the job queue is in-process. |
| Backups | Nightly CronJob, 02:17 UTC, `pg_dump -Fc` into a separate 20Gi PVC with 14-day retention. Helm does not wait for that PVC: local-path binds it with `WaitForFirstConsumer`. |
| Monitoring | Prometheus/Grafana from `deploy/monitoring/stack-values.yaml`; ServiceMonitor scrapes the API's `cm_*` metrics. |
| Exposure | Only 22 (operator IP), 6443 (operator IP), 80 and 443 are open in `sg-0df10276733972aae`. |

## Operations

```bash
export KUBECONFIG=~/.kube/changemedic-prod

# Health
kubectl -n changemedic get deploy,sts,ingress,certificate,pvc
kubectl -n changemedic logs deploy/changemedic --tail=100

# Upgrade after a code change (images must be re-imported on the node first)
cd ~/changemedic && git pull   # or fetch the bundle
./deploy/production/install.sh --host 13-127-104-120.nip.io

# Backup now, and restore
kubectl -n changemedic create job --from=cronjob/changemedic-backup backup-now
kubectl -n changemedic cp changemedic-postgres-0:/var/lib/postgresql/data/pgdata /tmp/pgdata  # not for live use
#   restore from a dump: kubectl -n changemedic exec -it changemedic-postgres-0 -- \
#     sh -c 'pg_restore -U changemedic -d changemedic -c /path/to/dump'

# Stop the instance when the demo is over (data stays on the EBS volume)
aws ec2 stop-instances --instance-ids i-0df53b6329b83db77 --region ap-south-1
aws ec2 start-instances --instance-ids i-0df53b6329b83db77 --region ap-south-1
```

## Restart with a stable address

The Elastic IP `13.127.104.120` (`eipalloc-0b011958f02c67274`) was **released on
2026-11-27**, and EC2 instance `i-0df53b6329b83db77` was **terminated on
2026-11-28** on request. A fresh deployment must create a new instance:
`./scripts/redeploy-fast.sh --create`. That means the ingress host,
`externalUrl`, k3s API SAN and both Let's Encrypt certificates must be updated
again on the next start (the old names belong to released addresses):

```bash
export KUBECONFIG=~/.kube/changemedic-prod
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  -f deploy/production/values.yaml \
  --set ingress.host=13-127-104-120.nip.io \
  --set externalUrl=https://13-127-104-120.nip.io --wait=false
kubectl -n changemedic describe certificate changemedic-tls
curl -fsS https://13-127-104-120.nip.io/healthz
```

`install.sh --host 13-127-104-120.nip.io` does the same thing plus the secret
and issuer/idempotency checks.

## Limits that are still honest

- **Single node.** A node failure is an outage; there is no second replica
  because the investigation queue is in-process and would double-run work.
  HA means moving that queue to a shared lock/queue first.
- **EBS volume, not S3.** Backups stay on a second PVC on the same node. The
  account denies `s3:*` as it denies `ecr:*`/`eks:*`; with S3 access, ship the
  dump off-node and snapshot the volumes.
- **Images built on the node.** CI already pushes the same tags to GHCR; the
  account has no pull credential here, so `imagePullPolicy: Never` is a
  deliberate choice, not an oversight.
- **nip.io** is a public resolution service. Use a real DNS name for anything
  that needs to survive it.
