#!/usr/bin/env bash
# Scripted game day against a running web console (ocs-demo), through its JSON API:
#
#   1. baseline        both OCS nodes up, SLO budget healthy
#   2. pod loss        ocs-b killed without DPR -> OCSNotReady + DRAUpstreamDown, traffic rehashed
#   3. recovery        ocs-b restarted, DRA reconnects with backoff
#   4. bad deploy      50 % of CCRs answered 5012 on both nodes -> fast burn page
#   5. rollback        faults removed, the short window clears the page
#
#   scripts/chaos-demo.sh                          # console on http://localhost:8000
#   BASE=https://your-demo.onrender.com scripts/chaos-demo.sh
#
# Needs curl and python3. Read-only except for the chaos actions it narrates.
set -euo pipefail

BASE=${BASE:-http://localhost:8000}
PY=${PYTHON:-python3}

say() { printf '\n\033[1m[%s] %s\033[0m\n' "$(date +%H:%M:%S)" "$*"; }
post() { curl -fsS -X POST -H 'Content-Type: application/json' -d "$2" "$BASE$1" >/dev/null; }

status() {
  curl -fsS "$BASE/api/overview" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
k = d["kpi"]
nodes = ", ".join("%s=%s" % (n["name"], "up" if n["up"] else "DOWN") for n in d["nodes"])
print("  nodes: %s | %.1f req/s | success %.2f %% | p99 %.1f ms | failovers %d"
      % (nodes, k["tps"], k["success_pct"], k["p99_ms"], k["failovers"]))'
  curl -fsS "$BASE/api/slo" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
for s in d["slos"]:
    rem = s["budget_remaining"]
    print("  SLO %s: budget %s" % (s["slo"], "n/a" if rem is None else "%.0f %%" % (rem * 100)))
for a in d["firing"] or [{"alert": "none firing", "severity": "", "detail": ""}]:
    print("  ALERT %-6s %s %s" % (a["severity"].upper(), a["alert"], a["detail"]))'
}

watch_for() {  # seconds
  for _ in $(seq 1 "$1"); do sleep 1; done
  status
}

curl -fsS -o /dev/null "$BASE/readyz" || { echo "console not ready at $BASE" >&2; exit 1; }
post /api/traffic '{"sps": 8}'

say "1. baseline"
watch_for 5

say "2. pod loss: ocs-b killed (no DPR, connections reset)"
post /api/chaos '{"target": "ocs-b", "action": "crash"}'
watch_for 6

say "3. recovery: ocs-b restarted; the DRA reconnects (CER/CEA) and rehashes"
post /api/chaos '{"target": "ocs-b", "action": "start"}'
watch_for 6

say "4. bad deploy: 50 % of CCRs answered 5012 on both nodes"
post /api/chaos '{"target": "ocs-a", "action": "errors", "value": 50}'
post /api/chaos '{"target": "ocs-b", "action": "errors", "value": 50}'
watch_for 8

say "5. rollback: faults removed; the 5 s window clears the page first"
post /api/chaos '{"target": "ocs-a", "action": "heal"}'
post /api/chaos '{"target": "ocs-b", "action": "heal"}'
watch_for 10

post /api/traffic '{"sps": 3}'
say "game day finished; postmortem template: docs/sre/postmortem-template.md"
