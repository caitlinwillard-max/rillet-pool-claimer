#!/usr/bin/env bash
# Prints the latest HEARTBEAT and recent claim lines for the Render pool-claimer worker.
# Needs $RENDER_API_KEY. Service id: $RENDER_SERVICE_ID, else /workspace/pool-claimer-render-ops/service.json.
# Usage: ./render_status.sh [claim_lines=15]
set -euo pipefail
N="${1:-15}" exec python3 - <<'EOF'
import json, os, sys, urllib.parse, urllib.request, urllib.error
OWNER = os.environ.get("RENDER_OWNER_ID", "tea-dcqlkoivcj2c73a1tr5g")
sid = os.environ.get("RENDER_SERVICE_ID")
if not sid:
    try: sid = json.load(open("/workspace/pool-claimer-render-ops/service.json"))["id"]
    except Exception: sys.exit("no service id: set RENDER_SERVICE_ID or create the service first")
def get(path, params):
    q = urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request("https://api.render.com/v1" + path + "?" + q,
        headers={"Authorization": "Bearer " + os.environ["RENDER_API_KEY"], "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        sys.exit("Render API HTTP %s: %s" % (e.code, e.read().decode()[:300]))
svc = get("/services/" + sid, {})
deps = get("/services/%s/deploys" % sid, {"limit": 1})
d = (deps[0].get("deploy", deps[0]) if deps else {})
print("service: %s  suspended=%s  latest deploy: %s (%s)" % (svc.get("name"), svc.get("suspended"), d.get("status"), d.get("finishedAt") or d.get("createdAt")))
def logs(limit, text=None):
    p = {"ownerId": OWNER, "resource": [sid], "direction": "backward", "limit": limit}
    if text: p["text"] = [text]
    j = get("/logs", p)
    return [l.get("message", "") for l in j.get("logs", [])]
try:
    hb = logs(1, "HEARTBEAT")
except Exception as e:
    hb = []; print("heartbeat lookup failed: %s" % e)
print("latest heartbeat:", hb[0] if hb else "(none found)")
n = int(os.environ.get("N", "15"))
try:
    recent = logs(100)
except Exception as e:
    recent = []; print("log lookup failed: %s" % e)
hits = [m for m in recent if "HEARTBEAT" not in m and any(w in m.lower() for w in ("claim", "error", "mode="))]
print("recent claim/error lines (last 100 log lines):")
for m in sorted(set(hits))[-n:]: print("  " + m[:400])
EOF
