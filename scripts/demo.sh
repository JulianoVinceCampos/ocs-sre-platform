#!/usr/bin/env bash
# Headless end-to-end run with the real CLIs, each in its own process, over real TCP:
#
#   ocs-loadgen (PGW + SMSC, writes a pcap) -> ocs-dra -> ocs-server x2
#
# then ocs-pcap analyses the capture, ocs-netprobe checks the DRA layer by layer, both OCS
# nodes are stopped with SIGTERM (graceful drain + DPR) and ocs-ra reconciles CDRs against
# the balance ledger. Any failed step fails the script. CI runs it (job e2e); the artifacts
# land in var/demo/.
#
#   scripts/demo.sh                     # 1000 sessions
#   SESSIONS=5000 CONCURRENCY=100 scripts/demo.sh
#
# Works from a checkout without installing (PYTHONPATH=src) or after `pip install -e .`.
set -euo pipefail

cd "$(dirname "$0")/.."
OUT=${OUT:-var/demo}
SESSIONS=${SESSIONS:-1000}
CONCURRENCY=${CONCURRENCY:-50}
PY=${PYTHON:-python3}
export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1

# Non-default ports so the script runs next to a compose stack or the web console.
OCS_A=13868 OCS_B=13869 DRA=13870 NCHF=18080 ADMIN_A=19301 ADMIN_B=19302 ADMIN_DRA=19300

rm -rf "$OUT"
mkdir -p "$OUT"
pids=()

cleanup() {
  for pid in "${pids[@]}"; do kill -TERM "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup EXIT

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

# Runs a console-script entry point without requiring it on PATH.
cli() {
  local module=$1
  shift
  "$PY" -c "import sys; from ${module} import main; sys.exit(main())" "$@"
}

wait_http() {  # url, what
  for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null "$1" 2>/dev/null; then return 0; fi
    sleep 0.25
  done
  echo "timeout waiting for $2 ($1)" >&2
  tail -n 20 "$OUT"/*.log >&2 || true
  return 1
}

step "starting ocs-a and ocs-b (in-memory store, 1000 synthetic subscribers each)"
for node in a b; do
  if [ "$node" = a ]; then diam=$OCS_A admin=$ADMIN_A nchf="127.0.0.1:$NCHF"; else diam=$OCS_B admin=$ADMIN_B nchf=""; fi
  OCS_ORIGIN_HOST="ocs-$node.ocs.lab" OCS_ORIGIN_REALM=ocs.lab \
  OCS_DIAMETER_LISTEN="127.0.0.1:$diam" OCS_HTTP_LISTEN="$nchf" OCS_ADMIN_LISTEN="127.0.0.1:$admin" \
  OCS_DATA_DIR="$OUT" OCS_DRAIN_SECONDS=2 OCS_LOG_LEVEL=INFO \
    cli ocs.server >"$OUT/ocs-$node.log" 2>&1 &
  pids+=($!)
done
wait_http "http://127.0.0.1:$ADMIN_A/readyz" ocs-a
wait_http "http://127.0.0.1:$ADMIN_B/readyz" ocs-b

step "starting ocs-dra in front of both nodes"
DRA_ORIGIN_HOST=dra-1.ocs.lab DRA_ORIGIN_REALM=ocs.lab \
DRA_LISTEN="127.0.0.1:$DRA" DRA_ADMIN_LISTEN="127.0.0.1:$ADMIN_DRA" \
DRA_UPSTREAMS="127.0.0.1:$OCS_A,127.0.0.1:$OCS_B" DRA_DISCOVERY_INTERVAL=1 DRA_WATCHDOG_INTERVAL=3 \
  cli ocs.dra.proxy >"$OUT/dra.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$ADMIN_DRA/readyz" ocs-dra
for _ in $(seq 1 40); do
  up=$(curl -fsS "http://127.0.0.1:$ADMIN_DRA/metrics" | grep -c '^dra_upstream_up{.*} 1' || true)
  [ "$up" -ge 2 ] && break
  sleep 0.25
done
echo "upstreams connected: $up"
[ "$up" -ge 2 ]

step "ocs-netprobe: DNS -> TCP -> CER/CEA -> DWR/DWA against the DRA"
cli ocs.tools.netprobe "127.0.0.1:$DRA" --count 3 | tee "$OUT/netprobe.txt"

step "ocs-loadgen: $SESSIONS sessions (data, voice, SMS, 10 % roaming) through the DRA, with capture"
cli ocs.tools.loadgen --target "127.0.0.1:$DRA" --sessions "$SESSIONS" --concurrency "$CONCURRENCY" \
  --roaming-ratio 0.1 --sms-ratio 0.2 --subscribers 1000 --seed 42 --pcap "$OUT/gy.pcap" \
  | tee "$OUT/loadgen.txt"

step "ocs-pcap: protocol analysis of the capture"
# The capture is written by the client tap with canonical addressing (server side
# 10.20.0.10:3868), so it opens in Wireshark with the Diameter dissector by default.
cli ocs.tools.diameter_pcap "$OUT/gy.pcap" | tee "$OUT/pcap.txt"
cli ocs.tools.diameter_pcap "$OUT/gy.pcap" --json >"$OUT/pcap.json"
"$PY" - "$OUT/pcap.json" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))["diameter"]
assert d["messages"] > 0 and d["decode_errors"] == 0 and d["unanswered"] == 0, d
print(f"pcap ok: {d['messages']} Diameter messages, 0 decode errors, 0 unanswered")
EOF

step "metrics snapshot"
curl -fsS "http://127.0.0.1:$ADMIN_A/metrics" >"$OUT/metrics-ocs-a.txt"
curl -fsS "http://127.0.0.1:$ADMIN_B/metrics" >"$OUT/metrics-ocs-b.txt"
curl -fsS "http://127.0.0.1:$ADMIN_DRA/metrics" >"$OUT/metrics-dra.txt"
grep -h '^dra_requests_total\|^dra_failovers_total' "$OUT/metrics-dra.txt" || true

step "graceful shutdown: SIGTERM -> /readyz 503 -> DPR -> drain -> exit"
cleanup
pids=()
grep -h '"event": *"shutdown' "$OUT"/ocs-*.log | head -n 4 || true

step "ocs-ra: CDRs (charged) vs balance ledger (debited)"
cli ocs.tools.revenue_assurance --cdr-dir "$OUT/cdr" --ledger-dir "$OUT/ledger" | tee "$OUT/ra.txt"

step "done: artifacts in $OUT/"
ls -1 "$OUT"
