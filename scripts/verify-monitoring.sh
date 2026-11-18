#!/usr/bin/env bash
# Prove the observability wiring, rather than assert it.
#
#   kubectl -n monitoring port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090 &
#   kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80 &
#   ./scripts/verify-monitoring.sh
#
# Checks, in the order that failures become confusing:
#   1. Prometheus is up and every scrape target ChangeMedic depends on is healthy
#   2. the alert rules are *loaded* (a PrometheusRule that exists but is not
#      selected is the silent failure this script exists to catch)
#   3. cm_* series and the demo workload's own series exist
#   4. Grafana serves both provisioned dashboards, and every panel returns data
#
# Exit code is non-zero if any check fails, so it can gate a release.
set -uo pipefail

PROM="${CM_PROM_URL:-http://127.0.0.1:9090}"
GRAFANA="${CM_GRAFANA_URL:-http://127.0.0.1:3000}"
GRAFANA_USER="${CM_GRAFANA_USER:-admin}"
GRAFANA_PASSWORD="${CM_GRAFANA_PASSWORD:-changemedic-grafana}"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

FAILED=0
ok()   { printf '  ok   %s\n' "$1"; }
bad()  { printf '  FAIL %s\n' "$1"; FAILED=1; }
note() { printf '%s\n' "$1"; }

note "== Prometheus at $PROM"
if ! curl -fsS "$PROM/-/ready" >/dev/null 2>&1; then
  bad "not reachable (is the port-forward running?)"
  exit 1
fi
ok "ready"

curl -fsS "$PROM/api/v1/targets?state=active" -o "$WORK/targets.json"
python3 - "$WORK/targets.json" <<'PY' || FAILED=1
import json, sys
d = json.load(open(sys.argv[1]))["data"]["activeTargets"]
required = {"changemedic": False, "demo-workloads": False, "demo-payments": False}
for t in d:
    job = t["labels"].get("job", "").split("/")[-1]
    if job in required:
        up = t["health"] == "up"
        required[job] = up or required[job]
        if not up:
            print(f"  FAIL target {job} is {t['health']}: {(t.get('lastError') or '')[:90]}")
for job, seen in required.items():
    print(f"  {'ok  ' if seen else 'FAIL'} scrape target {job} up")
sys.exit(0 if all(required.values()) else 1)
PY

note "== alert rules"
curl -fsS "$PROM/api/v1/rules?type=alert" -o "$WORK/rules.json"
python3 - "$WORK/rules.json" <<'PY' || FAILED=1
import json, sys
groups = json.load(open(sys.argv[1]))["data"]["groups"]
group = next((g for g in groups if g["name"] == "changemedic.workload"), None)
if group is None:
    print("  FAIL changemedic.workload group is not loaded by Prometheus")
    sys.exit(1)
unhealthy = [r["name"] for r in group["rules"] if r.get("health") != "ok"]
suffix = f" ({', '.join(unhealthy)})" if unhealthy else ""
print(f"  ok   {len(group['rules'])} rule(s) loaded, {len(unhealthy)} unhealthy{suffix}")
sys.exit(1 if unhealthy else 0)
PY

note "== series"
for expr in 'count({__name__=~"cm_.*"})' \
            'count(http_requests_total{namespace="demo"})' \
            'count(container_memory_working_set_bytes{namespace="demo"})'; do
  value=$(curl -fsS -G "$PROM/api/v1/query" --data-urlencode "query=$expr" 2>/dev/null |
    python3 -c 'import json,sys; r=json.load(sys.stdin)["data"]["result"]; print(int(float(r[0]["value"][1])) if r else 0)')
  if [ "${value:-0}" -gt 0 ]; then ok "$expr -> $value series"; else bad "$expr -> 0 series"; fi
done

note "== Grafana at $GRAFANA"
if ! curl -fsS -u "$GRAFANA_USER:$GRAFANA_PASSWORD" "$GRAFANA/api/health" >/dev/null 2>&1; then
  bad "not reachable with user $GRAFANA_USER (set CM_GRAFANA_PASSWORD)"
  exit 1
fi
ok "healthy"

for uid in changemedic-demo changemedic-admin; do
  if ! curl -fsS -u "$GRAFANA_USER:$GRAFANA_PASSWORD" \
      "$GRAFANA/api/dashboards/uid/$uid" -o "$WORK/$uid.json" 2>/dev/null; then
    bad "dashboard $uid is not provisioned"
    continue
  fi
  python3 - "$WORK/$uid.json" "$GRAFANA" "$GRAFANA_USER" "$GRAFANA_PASSWORD" <<'PY' || FAILED=1
import base64, json, sys, urllib.request

dashboard = json.load(open(sys.argv[1]))["dashboard"]
base, user, password = sys.argv[2:5]
auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
with_data = empty = 0
for panel in dashboard["panels"]:
    targets = panel.get("targets") or []
    if not targets:
        continue
    queries = [{
        "refId": chr(65 + i),
        "datasource": {"type": "prometheus", "uid": "prometheus"},
        "expr": t["expr"], "instant": False, "range": True,
        "intervalMs": 15000, "maxDataPoints": 60,
    } for i, t in enumerate(targets)]
    request = urllib.request.Request(
        base + "/api/ds/query",
        data=json.dumps({"queries": queries, "from": "now-1h", "to": "now"}).encode(),
        headers={"content-type": "application/json", "authorization": auth},
    )
    result = json.load(urllib.request.urlopen(request))
    series = sum(len(v.get("frames") or []) for v in result.get("results", {}).values())
    if series:
        with_data += 1
    else:
        empty += 1
        print(f"  FAIL panel '{panel['title']}' returned no data")
print(f"  {'ok  ' if not empty else 'FAIL'} {dashboard['title']}: "
      f"{with_data} panel(s) with data, {empty} empty")
sys.exit(1 if empty else 0)
PY
done

echo
if [ "$FAILED" -eq 0 ]; then echo "monitoring verified"; else echo "monitoring NOT verified"; fi
exit "$FAILED"
