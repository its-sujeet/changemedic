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
#   5. the console's dashboards return the same panels, scoped to the caller
#      (set CM_API_URL, or this section is skipped)
#
# Exit code is non-zero if any check fails, so it can gate a release.
set -uo pipefail

PROM="${CM_PROM_URL:-http://127.0.0.1:9090}"
GRAFANA="${CM_GRAFANA_URL:-http://127.0.0.1:3000}"
GRAFANA_USER="${CM_GRAFANA_USER:-admin}"
GRAFANA_PASSWORD="${CM_GRAFANA_PASSWORD:-changemedic-grafana}"

CM_API="${CM_API_URL:-}"
CM_ADMIN_EMAIL="${CM_ADMIN_EMAIL:-admin@changemedic.local}"
CM_ADMIN_PASSWORD="${CM_ADMIN_PASSWORD:-cm-admin-2026}"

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

note "== console dashboards"
if [ -z "$CM_API" ]; then
  note "  skip (set CM_API_URL=http://127.0.0.1:8083 after port-forwarding the API)"
elif ! curl -fsS "$CM_API/healthz" >/dev/null 2>&1; then
  bad "API not reachable at $CM_API"
else
  ok "API at $CM_API"
  python3 - "$CM_API" "$CM_ADMIN_EMAIL" "$CM_ADMIN_PASSWORD" "verify-$$-$RANDOM@example.com" <<'PY' || FAILED=1
import json, sys, urllib.error, urllib.request
from http.cookiejar import CookieJar, DefaultCookiePolicy

api, email, password, client_email = sys.argv[1:5]
fails = []

class LocalPolicy(DefaultCookiePolicy):
    # A production install sets externalUrl=https://..., so the session cookie
    # is Secure. This check talks to a local port-forward over plain HTTP; the
    # browser would send the cookie over https, the harness cannot.
    def return_ok_secure(self, cookie, request):
        return True

def session():
    jar = CookieJar(LocalPolicy())
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

def call(opener, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        api.rstrip("/") + path, data=data,
        headers={"content-type": "application/json", **(headers or {})},
        method="POST" if body is not None else "GET",
    )
    try:
        with opener.open(request) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"{}")
        except ValueError:
            return exc.code, {}

def check(condition, message):
    print(f"  {'ok  ' if condition else 'FAIL'} {message}")
    if not condition:
        fails.append(message)

admin = session()
status, me = call(admin, "/auth/login", {"email": email, "password": password})
check(status == 200, f"admin login ({status})")
csrf = me.get("csrf_token") or ""

status, projects = call(admin, "/projects")
ids = [p["id"] for p in projects] if isinstance(projects, list) else []
check(status == 200 and bool(ids), f"admin sees {len(ids)} project(s)")
if not ids:
    sys.exit(1)
project = ids[0]

status, body = call(admin, f"/dashboards/projects/{project}")
panels = body.get("panels") or []
check(status == 200 and len(panels) == 10 and body.get("available") is True,
      f"project dashboard {project}: {len(panels)}/10 panels, available={body.get('available')}")

status, body = call(admin, "/dashboards/control-plane")
panels = body.get("panels") or []
check(status == 200 and len(panels) == 9 and body.get("available") is True,
      f"control-plane dashboard: {len(panels)}/9 panels, available={body.get('available')}")

anon = session()
status, _ = call(anon, f"/dashboards/projects/{project}")
check(status == 401, f"anonymous project dashboard is refused ({status})")

status, invite = call(
    admin, "/auth/invites",
    {"email": client_email, "role": "client", "project_ids": [project]},
    {"X-CSRF-Token": csrf},
)
check(status == 201, f"invite created for {client_email} ({status})")
if status == 201:
    client = session()
    status, signed = call(
        client, "/auth/signup",
        {"token": invite["token"], "email": client_email, "password": "verify-long-enough"},
    )
    check(status == 200 and signed.get("user", {}).get("projects") == [project],
          f"client signed up, scoped to {project} ({status})")

    status, body = call(client, f"/dashboards/projects/{project}")
    check(status == 200 and len(body.get("panels") or []) == 10,
          f"client reads their own dashboard ({status})")

    status, _ = call(client, "/dashboards/control-plane")
    check(status == 403, f"client is refused the control plane ({status})")

    others = [i for i in ids if i != project]
    if others:
        status, _ = call(client, f"/dashboards/projects/{others[0]}")
        check(status == 404, f"client is refused another project, {others[0]} ({status})")

sys.exit(1 if fails else 0)
PY
fi

echo
if [ "$FAILED" -eq 0 ]; then echo "monitoring verified"; else echo "monitoring NOT verified"; fi
exit "$FAILED"
