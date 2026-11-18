# Observability wiring (optional on Minikube, expected on EKS)

ChangeMedic works without any of this: `CM_METRICS_SOURCE=auto` falls back to a
bounded replay against the live service when Prometheus has nothing to say, and
every scenario can be triggered by `POST /webhooks/alertmanager` directly.

These files are for the cluster that has a monitoring stack:

| file | what it is |
|---|---|
| `prometheus-rules.yaml` | `PrometheusRule` for the five scenarios + the error-rate alert. Each rule labels the alert with `service` and `namespace`, which is all ChangeMedic's webhook reads. |
| `changemedic-admin.json` | Admin dashboard: HTTP rate/latency/5xx, incident rate, stage p95, remediation outcomes, webhook volume, pulse probes, control-plane memory. Uses the `cm_*` metrics exported by ChangeMedic. |
| `grafana-dashboard.json` | Client dashboard: panels for the demo workload — requests by status, error rate (the series the `code_regression` rule reads), latency, restarts, memory against limit, replicas — plus incidents, deploys, pulse and remediation for one project, selected with the `namespace`/`service`/`project` variables. |
| `stack-values.yaml` | Ready-made `kube-prometheus-stack` values for a single-node k3s: 7-day retention on `local-path`, namespace-wide ServiceMonitor discovery, and an Alertmanager webhook pointed at `/webhooks/alertmanager`. |

## Installing on k3s / EC2 (~1.5 GB, the deployment in `docs/status.md`)

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update

helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace -f deploy/monitoring/stack-values.yaml --timeout 10m

kubectl apply -f deploy/monitoring/prometheus-rules.yaml
kubectl create configmap changemedic-dashboards -n monitoring \
  --from-file=changemedic-demo.json=deploy/monitoring/grafana-dashboard.json \
  --from-file=changemedic-admin.json=deploy/monitoring/changemedic-admin.json
kubectl label configmap changemedic-dashboards -n monitoring grafana_dashboard=1

# Scrape ChangeMedic's own cm_* metrics:
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  --reuse-values --set monitoring.serviceMonitor.enabled=true

kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80
```

Alertmanager posts to `/webhooks/alertmanager`, so the same five scenarios fire
automatically. ChangeMedic's built-in 15 s watcher stays on as a second path:
if Alertmanager is absent, nothing is lost.

## Installing on Minikube (optional, ~2 GB)

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
minikube -p changemedic addons enable metrics-server

helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace \
  --set prometheus.prometheusSpec.podMonitorSelectorNilUsesHelmValues=false \
  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \
  --set prometheus.prometheusSpec.podMonitorNamespaceSelector='{}' \
  --set grafana.sidecar.dashboards.enabled=true

kubectl apply -f deploy/monitoring/prometheus-rules.yaml
kubectl create configmap changemedic-dashboard -n monitoring \
  --from-file=changemedic-demo.json=deploy/monitoring/grafana-dashboard.json \
  --from-file=changemedic-admin.json=deploy/monitoring/changemedic-admin.json
kubectl label configmap changemedic-dashboard -n monitoring grafana_dashboard=1

# Let Prometheus scrape ChangeMedic's own cm_* metrics:
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  --set monitoring.serviceMonitor.enabled=true

kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80
```

Then point ChangeMedic at it: the chart already defaults `CM_PROMETHEUS_URL` to
`http://prometheus-operated.monitoring.svc:9090`, and set
`CM_METRICS_SOURCE=prometheus` to forbid the fallback probe.

Scraping: the demo chart exposes `/metrics` on the workload's own port, and the
pod template carries `app.kubernetes.io/name: payments-api`, so a plain
`PodMonitor` (or the annotation-based scrape config of your choice) is enough.
With kube-prometheus-stack's default pod relabelling the series arrive with
`namespace` and `pod` labels — which is exactly what the PromQL in
`changemedic/metrics.py` selects on (`pod=~"payments-api-.*"`).

## What the probe does instead

Without Prometheus, stage 2 replays the *project's* probe through a
port-forward — 20 `POST /charge` requests for the demo workload, whatever the
project describes for anything else (`POST /projects`, `probe`). Stage 6 and
stage 8 send the same request, so "before" and "after" are comparable. It is
skipped whenever the pods are not Ready — a replay against a CrashLooping pod
measures the rollout, not the code.
