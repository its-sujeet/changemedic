# Observability wiring

ChangeMedic works without any of this: `CM_METRICS_SOURCE=auto` falls back to a
bounded replay against the live service when Prometheus has nothing to say, and
every scenario can be triggered by `POST /webhooks/alertmanager` directly.

These files are for the cluster that has a monitoring stack:

| file | what it is |
|---|---|
| `stack-values.yaml` | Ready-made `kube-prometheus-stack` values for a small single node: 7-day retention, namespace-wide ServiceMonitor/PodMonitor/PrometheusRule discovery, a receiver named `null` for cluster noise, and an Alertmanager child route that forwards only `service=~"checkout-api\|payments-api"` to `/webhooks/alertmanager`. |
| `prometheus-rules.yaml` | `PrometheusRule` for the five scenarios + `HighErrorRate`. Every alert labels itself with `service` and `namespace` — the two labels ChangeMedic's webhook reads — and `service` comes from the workload, not from a hard-coded name. |
| `demo-podmonitor.yaml` | Two `PodMonitor`s that scrape the demo workloads' `/metrics` and relabel `service=<name>` onto every series, so one alert rule works for both. |
| `changemedic-admin.json` | Admin dashboard: HTTP rate/latency/5xx, incident rate, stage p95, remediation outcomes, webhook volume, pulse probes, control-plane memory. Uses the `cm_*` metrics exported by ChangeMedic. |
| `grafana-dashboard.json` | Client dashboard: requests by status, error rate (the series the `code_regression` rule reads), latency, restarts, memory against limit, replicas — plus incidents, deploys, pulse and remediation for one project, selected with the `namespace`/`service`/`project` variables. |

## The same panels inside ChangeMedic

Grafana is the operator surface. It is not the developer surface: the variables
above are editable, so a client who can open the dashboard can retype them and
read another project. The console therefore serves its own copy of these panels
from `services/changemedic-api/changemedic/dashboards.py`, with the *same* PromQL:

| endpoint | who | panels |
|---|---|---|
| `GET /dashboards/projects/{slug}` | a member of that project, or an admin | 10: requests, error rate, latency, restarts, memory, replicas, incidents, deploys, pulses, remediations |
| `GET /dashboards/control-plane` | admin only (`403` otherwise) | 9: route rate/p95/5xx, incidents, stage p95, remediations, webhooks, pulse, memory |

The scope is not a filter: the queries are built from the project row the actor
may see (`auth.assert_project`), so there is no request parameter that widens
them, and a stored name that cannot be a Kubernetes name is refused instead of
interpolated. An unreachable Prometheus is reported per panel, not as an error
page. Console routes: `#/dashboards` and `#/projects/<slug>/dashboard` (`d`).


## Install

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update

# k3s / EC2
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace -f deploy/monitoring/stack-values.yaml --timeout 15m

# minikube: the file asks for k3s's `local-path` class, the local cluster has `standard`
#   ... --set prometheus.prometheusSpec.storageSpec.volumeClaimTemplate.spec.storageClassName=standard

# rules and pod monitors MUST be created in the monitoring namespace: the
# operator only looks for them there, and one applied to `default` is accepted
# by the API and then silently never evaluated.
kubectl apply -n monitoring -f deploy/monitoring/prometheus-rules.yaml
kubectl apply -f deploy/monitoring/demo-podmonitor.yaml

# dashboards are picked up by the Grafana sidecar, which watches for this label
kubectl create configmap changemedic-dashboards -n monitoring \
  --from-file=changemedic-demo.json=deploy/monitoring/grafana-dashboard.json \
  --from-file=changemedic-admin.json=deploy/monitoring/changemedic-admin.json \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl label configmap changemedic-dashboards -n monitoring grafana_dashboard=1 --overwrite

# scrape ChangeMedic's own cm_* metrics
helm upgrade changemedic deploy/charts/changemedic -n changemedic \
  --reuse-values --set monitoring.serviceMonitor.enabled=true --set metrics.source=prometheus

kubectl -n monitoring port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090 &
kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80 &
```

Grafana's admin password comes from the release:
`kubectl -n monitoring get secret monitoring-grafana -o jsonpath='{.data.admin-password}' | base64 -d`.
The Prometheus datasource is provisioned with uid `prometheus`; the client
dashboard's `DS_PROMETHEUS` variable carries that uid as its `current` value, so
panels resolve without anyone picking a datasource by hand.

## Prove it, do not assume it

```bash
./scripts/verify-monitoring.sh
```

It checks, in the order that failures become confusing:

1. Prometheus is reachable and the `changemedic`, `demo-workloads` and
   `demo-payments` targets are all `up`;
2. the `changemedic.workload` rule group is **loaded** (a `PrometheusRule` that
   exists but was not selected is the silent failure this script exists for),
   with 0 unhealthy rules;
3. `cm_*`, `http_requests_total{namespace="demo"}` and cAdvisor series exist;
4. Grafana serves both dashboards and every panel returns data through
   `/api/ds/query` — 10/10 client and 9/9 admin on the reference run;
5. with `CM_API_URL` set, ChangeMedic's own dashboards return the same counts,
   and a freshly invited client is refused the control plane (`403`) and another
   project (`404`).

Exit code is non-zero on any failure, so it can gate a release. Override
`CM_PROM_URL`, `CM_GRAFANA_URL`, `CM_GRAFANA_USER`, `CM_GRAFANA_PASSWORD`,
`CM_API_URL`, `CM_ADMIN_EMAIL`, `CM_ADMIN_PASSWORD` for a remote install.
`kubectl -n changemedic port-forward svc/changemedic 8083:80 &` is the API.

## Notes that cost time to learn

- `alertmanager.config.receivers` **replaces** the chart's list; the chart's
  Watchdog route still points at a receiver named `null`. Leave `- name: "null"`
  in the list or the operator refuses the config (`undefined receiver "null"
  used in route`) and never creates the StatefulSet.
- `ruleSelectorNilUsesHelmValues` defaults to `true`, which drops any
  `PrometheusRule` without `release=monitoring`. `stack-values.yaml` sets it to
  `false` and clears the rule namespace selector.
- Routed noise matters: with the default single receiver, every etcd/kubelet
  alert becomes a ChangeMedic incident. `stack-values.yaml` sends them to
  `null` and forwards only the demo services.
- Stage 8 must not read a window that still contains the failure. The service
  waits `CM_VERIFY_SETTLE_SECONDS` (75) and then reads `CM_VERIFY_WINDOW` (`1m`).

## What the probe does instead

Without Prometheus, stage 2 replays the *project's* probe through a
port-forward — 20 `POST /charge` requests for the demo workload, whatever the
project describes for anything else (`POST /projects`, `probe`). Stage 6 and
stage 8 send the same request, so "before" and "after" are comparable. It is
skipped whenever the pods are not Ready — a replay against a CrashLooping pod
measures the rollout, not the code.
