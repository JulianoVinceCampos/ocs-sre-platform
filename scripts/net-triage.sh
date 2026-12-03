#!/usr/bin/env bash
# net-triage.sh - read-only L3/L4/L7 triage of a Diameter peer, bottom-up:
# DNS -> route -> TCP connect -> path MTU -> socket state -> kernel counters ->
# conntrack -> firewall -> Diameter CER/DWR (ocs-netprobe).
#
# Usage: scripts/net-triage.sh HOST PORT [REALM]
#
# Nothing is changed on the host. The script opens short TCP connections to HOST:PORT
# (the peer may log a connection closed before CER) and sends ICMP echo for the MTU
# probe. Steps degrade to WARN when a tool or a privilege is missing; run as root for the
# firewall and per-process socket views.
#
# Exit status: 0 no FAIL (WARNs allowed), 1 at least one FAIL, 64 usage error.
#
# Tunables (environment): TRIAGE_TIMEOUT (s, default 3), TRIAGE_SAMPLE_SECONDS (default 5),
# TRIAGE_TCP_ATTEMPTS (default 3), NETPROBE (default ocs-netprobe).
# Decision tree and next steps: docs/runbooks/network-triage.md

set -Eeuo pipefail

readonly SCRIPT_NAME=${0##*/}
readonly TIMEOUT_S=${TRIAGE_TIMEOUT:-3}
readonly SAMPLE_S=${TRIAGE_SAMPLE_SECONDS:-5}
readonly TCP_ATTEMPTS=${TRIAGE_TCP_ATTEMPTS:-3}
readonly NETPROBE=${NETPROBE:-ocs-netprobe}

trap 'printf "%s: internal error at line %d: %s\n" "$SCRIPT_NAME" "$LINENO" "$BASH_COMMAND" >&2' ERR

usage() {
  cat >&2 <<EOF
Usage: $SCRIPT_NAME HOST PORT [REALM]

  HOST   Diameter peer (name or IP), e.g. ocs-0.ocs-headless.ocs.svc.cluster.local
  PORT   Diameter port, usually 3868
  REALM  optional Diameter realm for NAPTR/SRV peer discovery checks (RFC 6733 5.2)

Example: $SCRIPT_NAME dra.ocs.svc.cluster.local 3868 ocs.lab
EOF
  exit 64
}

[[ $# -ge 2 && $# -le 3 ]] || usage
readonly HOST=$1 PORT=$2 REALM=${3:-}
if ! [[ $PORT =~ ^[0-9]{1,5}$ ]] || ((10#$PORT < 1 || 10#$PORT > 65535)); then
  printf '%s: invalid port: %s\n' "$SCRIPT_NAME" "$PORT" >&2
  usage
fi

if [[ -t 1 ]]; then
  C_OK=$'\e[32m' C_WARN=$'\e[33m' C_FAIL=$'\e[31m' C_DIM=$'\e[2m' C_BOLD=$'\e[1m' C_RST=$'\e[0m'
else
  C_OK='' C_WARN='' C_FAIL='' C_DIM='' C_BOLD='' C_RST=''
fi

declare -i N_OK=0 N_WARN=0 N_FAIL=0

ok() {
  printf '  %s[ OK ]%s %s\n' "$C_OK" "$C_RST" "$1"
  N_OK+=1
}
warn() {
  printf '  %s[WARN]%s %s\n' "$C_WARN" "$C_RST" "$1"
  [[ -z ${2:-} ]] || hint "$2"
  N_WARN+=1
}
fail() {
  printf '  %s[FAIL]%s %s\n' "$C_FAIL" "$C_RST" "$1"
  [[ -z ${2:-} ]] || hint "$2"
  N_FAIL+=1
}
hint() { printf '         %shint: %s%s\n' "$C_DIM" "$1" "$C_RST"; }
info() { printf '         %s\n' "$1"; }
section() { printf '\n%s== %s ==%s\n' "$C_BOLD" "$1" "$C_RST"; }
have() { command -v "$1" >/dev/null 2>&1; }

is_ipv4() { [[ $1 =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }
is_ipv6() { [[ $1 == *:* ]]; }

# Wall clock in microseconds without forking date(1) when bash >= 5 is available.
now_us() {
  if [[ -n ${EPOCHREALTIME:-} ]]; then
    local t=${EPOCHREALTIME/[.,]/}
    printf '%s\n' "$t"
  else
    printf '%s\n' "$(($(date +%s%N) / 1000))"
  fi
}

TARGET_IP=""   # first resolved address, used by every step below
EGRESS_DEV=""

# ------------------------------------------------------------------------------- DNS
check_dns() {
  section "1. DNS"
  if is_ipv4 "$HOST" || is_ipv6 "$HOST"; then
    TARGET_IP=$HOST
    ok "HOST is a literal address ($HOST); resolution skipped"
  else
    local v4="" v6=""
    # getent follows nsswitch (/etc/hosts, search domains, ndots): what the OCS/DRA
    # process actually resolves. dig only shows what the DNS server answers.
    if have getent; then
      v4=$(getent ahostsv4 "$HOST" 2>/dev/null | awk '{print $1}' | sort -u | paste -sd' ' -) || true
      v6=$(getent ahostsv6 "$HOST" 2>/dev/null | awk '$1 !~ /^::ffff:/ {print $1}' | sort -u | paste -sd' ' -) || true
    elif have dig; then
      v4=$(dig +short +time="$TIMEOUT_S" +tries=1 A "$HOST" 2>/dev/null | grep -E '^[0-9.]+$' | paste -sd' ' -) || true
      v6=$(dig +short +time="$TIMEOUT_S" +tries=1 AAAA "$HOST" 2>/dev/null | grep ':' | paste -sd' ' -) || true
    else
      warn "neither getent nor dig available; cannot resolve $HOST" "install libc-bin or dnsutils/bind-utils"
      return
    fi

    if [[ -z $v4 && -z $v6 ]]; then
      fail "$HOST does not resolve (A/AAAA)" \
        "Kubernetes: check the Service/headless Service exists and has ready endpoints; outside: /etc/resolv.conf, search domains"
      return
    fi
    ok "A: ${v4:-none} | AAAA: ${v6:-none}"
    TARGET_IP=${v4%% *}
    [[ -n $TARGET_IP ]] || TARGET_IP=${v6%% *}
    if [[ -n $v4 && -n $v6 ]]; then
      info "dual-stack name; the client may prefer IPv6 (RFC 6724). Steps below use $TARGET_IP"
    fi
    local n_addr
    n_addr=$(wc -w <<<"$v4 $v6")
    if ((n_addr > 1)); then
      info "$n_addr addresses: a headless Service returns one per pod; each one is a separate Diameter peer"
    fi
    if have dig; then
      local ttl
      ttl=$(dig +noall +answer +time="$TIMEOUT_S" +tries=1 A "$HOST" 2>/dev/null | awk 'NR==1 {print $2}') || true
      [[ -z $ttl ]] || info "DNS TTL ${ttl}s (DRA_DISCOVERY_INTERVAL should not be much shorter)"
    fi
  fi

  [[ -n $REALM ]] || return 0
  if ! have dig; then
    warn "dig not available; NAPTR/SRV checks for realm $REALM skipped" "install dnsutils (Debian/Ubuntu) or bind-utils (RHEL)"
    return
  fi

  # RFC 6733 5.2 / RFC 6408: S-NAPTR with service tag aaa+ap<application id>; DCCA
  # (Gy/Ro) is application 4, protocol tags diameter.tcp / diameter.sctp / diameter.tls.tcp.
  # RFC 3588 legacy tags: AAA+D2T (TCP), AAA+D2S (SCTP).
  local naptr srv
  naptr=$(dig +short +time="$TIMEOUT_S" +tries=1 NAPTR "$REALM" 2>/dev/null) || true
  if [[ -z $naptr ]]; then
    warn "no NAPTR record for realm $REALM" \
      "fine with static peer configuration (DRA_UPSTREAMS); dynamic peer discovery needs NAPTR -> SRV -> A/AAAA"
  elif grep -qi 'aaa+ap4:diameter' <<<"$naptr"; then
    ok "NAPTR advertises Diameter Credit-Control (aaa+ap4) for $REALM"
    info "$(head -n 3 <<<"$naptr" | paste -sd'|' -)"
  elif grep -qiE 'aaa\+d2[ts]' <<<"$naptr"; then
    warn "NAPTR for $REALM uses legacy RFC 3588 tags (AAA+D2T/D2S) only" \
      "RFC 6733 peers look for aaa+ap4:diameter.tcp; publish both during migration"
  else
    warn "NAPTR for $REALM has no Diameter service" "expected service tag aaa+ap4:diameter.tcp (RFC 6408)"
  fi

  srv=$(dig +short +time="$TIMEOUT_S" +tries=1 SRV "_diameter._tcp.$REALM" 2>/dev/null) || true
  if [[ -z $srv ]]; then
    warn "no SRV record _diameter._tcp.$REALM" "TLS peers use _diameters._tcp; SCTP peers _diameter._sctp"
  else
    ok "SRV _diameter._tcp.$REALM: $(paste -sd'|' - <<<"$srv")"
    if ! awk -v p="$PORT" '$3 == p {found=1} END {exit !found}' <<<"$srv"; then
      warn "no SRV target uses port $PORT" "peers discovered via DNS will connect to the SRV port, not to $PORT"
    fi
  fi
}

# ----------------------------------------------------------------------------- route
check_route() {
  section "2. Route"
  if ! have ip; then
    warn "iproute2 (ip) not available; route check skipped" "install iproute2"
    return
  fi
  local out
  if ! out=$(ip route get "$TARGET_IP" 2>&1); then
    fail "no route to $TARGET_IP: $out" "check the default route, VPC/VNet route tables and the pod CIDR routes"
    return
  fi
  out=$(head -n 1 <<<"$out")
  EGRESS_DEV=$(awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}' <<<"$out")
  local via src
  via=$(awk '{for (i = 1; i < NF; i++) if ($i == "via") {print $(i + 1); exit}}' <<<"$out")
  src=$(awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}' <<<"$out")
  case $out in
    unreachable* | prohibit* | blackhole*)
      fail "route to $TARGET_IP is '$out'" "a reject/blackhole route is installed for this destination"
      return
      ;;
  esac
  ok "dev ${EGRESS_DEV:-?} via ${via:-direct} src ${src:-?}"
  if [[ -n $EGRESS_DEV ]] && [[ -r /sys/class/net/$EGRESS_DEV/mtu ]]; then
    info "egress interface MTU $(<"/sys/class/net/$EGRESS_DEV/mtu")"
  fi
}

# ------------------------------------------------------------------------------- TCP
check_tcp() {
  section "3. TCP connect ($TCP_ATTEMPTS attempts, ${TIMEOUT_S}s timeout)"
  if ! have timeout; then
    warn "coreutils timeout not available; TCP connect check skipped" "an unanswered SYN would block for minutes without it"
    return
  fi
  local i t0 t1 c0 c1 err rc ms times=()
  for ((i = 1; i <= TCP_ATTEMPTS; i++)); do
    t0=$(now_us)
    rc=0
    # The child timestamps the connect() itself so process start-up is not counted;
    # the outer measurement is only a fallback for bash < 5 (no EPOCHREALTIME).
    # shellcheck disable=SC2016  # expanded by the inner bash, on purpose
    err=$(timeout "$TIMEOUT_S" bash -c \
      'a=${EPOCHREALTIME:-}; exec 3<>"/dev/tcp/$1/$2" || exit 1; printf "%s %s\n" "$a" "${EPOCHREALTIME:-}"' \
      _ "$TARGET_IP" "$PORT" 2>&1) || rc=$?
    t1=$(now_us)
    if ((rc == 0)); then
      read -r c0 c1 <<<"$err" || true
      if [[ -n ${c0:-} && -n ${c1:-} ]]; then
        t0=${c0/[.,]/}
        t1=${c1/[.,]/}
      fi
      ms=$(awk -v d="$((10#$t1 - 10#$t0))" 'BEGIN {printf "%.1f", d / 1000}')
      times+=("$ms")
      continue
    fi
    ms=$(awk -v d="$((10#$t1 - 10#$t0))" 'BEGIN {printf "%.1f", d / 1000}')
    if ((rc == 124)); then
      fail "attempt $i: no answer to SYN after ${TIMEOUT_S}s (silently dropped)" \
        "filtered: security group/NACL, NetworkPolicy, host firewall DROP, or conntrack table full (step 7)"
    elif [[ $err == *"refused"* ]]; then
      fail "attempt $i: connection refused (RST) in ${ms} ms" \
        "host reachable but nothing listens on $PORT: process down, wrong port, or a firewall REJECT with tcp-reset"
    elif [[ $err == *"No route"* || $err == *"unreachable"* ]]; then
      fail "attempt $i: ICMP unreachable: ${err##*: }" \
        "a router or firewall REJECT answered with ICMP; compare with the route in step 2"
    else
      fail "attempt $i: ${err:-exit $rc}"
    fi
    return
  done
  ok "connected $TCP_ATTEMPTS/$TCP_ATTEMPTS, handshake ms: ${times[*]}"
  local worst
  worst=$(printf '%s\n' "${times[@]}" | sort -n | tail -n 1)
  if awk -v w="$worst" 'BEGIN {exit !(w > 100)}'; then
    warn "slow TCP handshake (worst ${worst} ms)" \
      "SYN retransmission (1 s+) or a long path; inside one site expect < 5 ms. Compare with step 6 counters"
  fi
}

# ------------------------------------------------------------------------- path MTU
check_pmtu() {
  section "4. Path MTU (ICMP echo, DF set)"
  if ! have ping; then
    warn "ping not available; MTU probe skipped" "install iputils-ping"
    return
  fi
  if [[ $EGRESS_DEV == lo ]]; then
    ok "destination is local (loopback); path MTU not applicable"
    return
  fi
  local fam=() hdr=28
  if is_ipv6 "$TARGET_IP"; then
    fam=(-6)
    hdr=48
  fi
  local out
  if ! out=$(ping ${fam[@]+"${fam[@]}"} -n -c 1 -W "$TIMEOUT_S" "$TARGET_IP" 2>&1); then
    if [[ $out == *"not permitted"* || $out == *"Permission denied"* ]]; then
      warn "ping not permitted (no CAP_NET_RAW, net.ipv4.ping_group_range)" "run from the node or as root"
    else
      warn "no ICMP echo reply from $TARGET_IP; MTU probe inconclusive" \
        "ICMP is often filtered. If large CCAs stall while DWR/DWA work, suspect a PMTU black hole anyway"
    fi
    return
  fi

  # 1500 (Ethernet) and 1400 (typical after GTP/IPsec/VXLAN overhead), plus the egress
  # interface MTU when it differs (jumbo frames inside a VPC, smaller overlay MTUs).
  local sizes=(1472 1372) size dev_mtu
  if [[ -n $EGRESS_DEV && -r /sys/class/net/$EGRESS_DEV/mtu ]]; then
    dev_mtu=$(<"/sys/class/net/$EGRESS_DEV/mtu")
    if ((dev_mtu != 1500 && dev_mtu >= 1280 && dev_mtu <= 9216)); then
      sizes=("$((dev_mtu - hdr))" "${sizes[@]}")
    fi
  fi
  if ((hdr == 48)); then
    sizes=("${sizes[@]/#1472/1452}")
    sizes=("${sizes[@]/#1372/1352}")
  fi

  local largest_ok=0 smallest_fail=0
  for size in "${sizes[@]}"; do
    if out=$(ping ${fam[@]+"${fam[@]}"} -n -c 2 -i 0.2 -W "$TIMEOUT_S" -M "do" -s "$size" "$TARGET_IP" 2>&1); then
      ok "$((size + hdr))-byte packets pass unfragmented"
      if ((size > largest_ok)); then largest_ok=$size; fi
    else
      local local_mtu
      local_mtu=$(grep -oE 'mtu ?= ?[0-9]+' <<<"$out" | grep -oE '[0-9]+$' | head -n 1) || true
      if [[ -n $local_mtu ]]; then
        warn "$((size + hdr))-byte packets rejected locally: route MTU is $local_mtu" \
          "the kernel already learned a smaller path MTU (ICMP frag-needed received) or the interface is smaller"
      else
        warn "$((size + hdr))-byte packets with DF are lost on the path"
      fi
      if ((smallest_fail == 0 || size < smallest_fail)); then smallest_fail=$size; fi
    fi
  done
  if ((smallest_fail > 0 && largest_ok > 0 && largest_ok < smallest_fail)); then
    hint "path MTU is between $((largest_ok + hdr)) and $((smallest_fail + hdr)) bytes (tunnel/IPsec/overlay overhead)"
    hint "with ICMP frag-needed blocked, large Diameter messages (CCA with many MSCC AVPs) stall while DWR/DWA pass:"
    hint "allow ICMP type 3 code 4 (ICMPv6 type 2) or clamp the TCP MSS on the path"
  fi
}

# ---------------------------------------------------------------------- socket state
check_sockets() {
  section "5. Established Diameter sockets (ss -tinp)"
  if ! have ss; then
    warn "ss not available; socket inspection skipped" "install iproute2"
    return
  fi
  local dst=$TARGET_IP out
  is_ipv6 "$dst" && dst="[$dst]"
  # Both directions: this host as client (dport) or as server for the peer (sport).
  out=$(ss -H -tinp state established "( dport = :$PORT or sport = :$PORT )" dst "$dst" 2>/dev/null) || true
  if [[ -z $out ]]; then
    warn "no established connection between this host and $TARGET_IP on port $PORT" \
      "peer state machine not Open: check CER/CEA (step 9) and logs with event=peer.disconnected"
    return
  fi

  # ss prints the socket line followed by an indented TCP_INFO line.
  local conns
  conns=$(awk '/^[[:space:]]/ {next} {n++} END {print n + 0}' <<<"$out")
  ok "$conns established connection(s)"
  local line rtt retrans cwnd unacked lost
  while IFS= read -r line; do
    [[ $line =~ rtt: ]] || continue
    rtt=$(grep -oE '\brtt:[0-9.]+/[0-9.]+' <<<"$line" | cut -d: -f2) || true
    retrans=$(grep -oE '\bretrans:[0-9]+/[0-9]+' <<<"$line" | cut -d: -f2) || true
    cwnd=$(grep -oE '\bcwnd:[0-9]+' <<<"$line" | cut -d: -f2) || true
    unacked=$(grep -oE '\bunacked:[0-9]+' <<<"$line" | cut -d: -f2) || true
    lost=$(grep -oE '\blost:[0-9]+' <<<"$line" | cut -d: -f2) || true
    info "rtt(avg/var ms)=${rtt:-?} retrans(cur/total)=${retrans:-0/0} cwnd=${cwnd:-?} unacked=${unacked:-0} lost=${lost:-0}"
    if [[ -n $retrans && ${retrans#*/} -gt 0 ]]; then
      warn "connection has retransmitted ${retrans#*/} segment(s)" \
        "loss on the path; Diameter over TCP is head-of-line blocked, so every loss delays all CCRs behind it"
    fi
    if [[ -n $rtt ]] && awk -v r="${rtt%%/*}" 'BEGIN {exit !(r > 20)}'; then
      warn "smoothed RTT ${rtt%%/*} ms" "high for a Diameter hop inside one site; check routing, cross-AZ/region paths and queuing"
    fi
  done <<<"$out"
}

# ------------------------------------------------------------------- kernel counters
read_tcp_counters() {
  if have nstat; then
    # -a absolute, -s do not update the history file (read-only), -z include zeros.
    nstat -asz 2>/dev/null | awk 'NR > 1 && $1 !~ /^#/ {print $1, $2}'
  elif [[ -r /proc/net/snmp && -r /proc/net/netstat ]]; then
    awk '{
           if (seen[$1]++) {
             for (i = 2; i <= NF; i++) print substr($1, 1, length($1) - 1) name[$1, i], $i
           } else {
             for (i = 2; i <= NF; i++) name[$1, i] = $i
           }
         }' /proc/net/snmp /proc/net/netstat
  fi
}

check_kernel_counters() {
  section "6. Kernel TCP counters (delta over ${SAMPLE_S}s, whole host)"
  local before after
  before=$(read_tcp_counters)
  if [[ -z $before ]]; then
    warn "neither nstat nor /proc/net/{snmp,netstat} readable; skipped"
    return
  fi
  sleep "$SAMPLE_S"
  after=$(read_tcp_counters)

  local -A d=()
  local k v
  while read -r k v; do d[$k]=$v; done < <(
    awk 'NR == FNR {b[$1] = $2; next} ($1 in b) {print $1, $2 - b[$1]}' <(printf '%s\n' "$before") <(printf '%s\n' "$after")
  )
  local out=${d[TcpOutSegs]:-0} rtx=${d[TcpRetransSegs]:-0}
  local drops=${d[TcpExtListenDrops]:-0} ovf=${d[TcpExtListenOverflows]:-0}
  local synrtx=${d[TcpExtTCPSynRetrans]:-0} tmo=${d[TcpExtTCPTimeouts]:-0}
  info "OutSegs=$out RetransSegs=$rtx SynRetrans=$synrtx Timeouts=$tmo ListenDrops=$drops ListenOverflows=$ovf"

  if ((out > 0)) && awk -v r="$rtx" -v o="$out" 'BEGIN {exit !(r / o > 0.01)}'; then
    warn "retransmission ratio above 1 % on this host" "path loss or congestion; correlate with step 5 per-connection retrans"
  else
    ok "retransmission ratio below 1 %"
  fi
  if ((ovf > 0 || drops > 0)); then
    warn "listen queue overflow/drops ($ovf/$drops): SYNs or completed handshakes discarded" \
      "the server (this host) does not accept() fast enough: raise net.core.somaxconn and the listen backlog, check CPU/GIL saturation"
  else
    ok "no listen queue drops"
  fi
  if ((synrtx > 0)); then
    warn "$synrtx SYN retransmission(s) during the sample" "SYNs lost or unanswered somewhere on this host's paths"
  fi
}

# ------------------------------------------------------------------------- conntrack
check_conntrack() {
  section "7. Conntrack table"
  local cnt_f=/proc/sys/net/netfilter/nf_conntrack_count max_f=/proc/sys/net/netfilter/nf_conntrack_max
  if [[ ! -r $cnt_f || ! -r $max_f ]]; then
    ok "nf_conntrack not loaded or not visible here (no stateful NAT/firewall on this host)"
    return
  fi
  local cnt max pct
  cnt=$(<"$cnt_f")
  max=$(<"$max_f")
  pct=$((max > 0 ? cnt * 100 / max : 0))
  if ((pct >= 90)); then
    fail "conntrack ${cnt}/${max} (${pct} %)" \
      "new flows are dropped when full ('nf_conntrack: table full' in dmesg); raise nf_conntrack_max or NOTRACK long-lived Diameter peers"
  elif ((pct >= 75)); then
    warn "conntrack ${cnt}/${max} (${pct} %)" "approaching the limit; check for connection churn (peers reconnecting in a loop)"
  else
    ok "conntrack ${cnt}/${max} (${pct} %)"
  fi
  if have conntrack; then
    local stats
    if stats=$(conntrack -S 2>/dev/null); then
      local dropped
      dropped=$(grep -oE '\b(drop|early_drop|insert_failed)=[0-9]+' <<<"$stats" | awk -F= '{s += $2} END {print s + 0}') || dropped=0
      if ((dropped > 0)); then
        warn "conntrack drop/early_drop/insert_failed since boot: $dropped" "insert_failed under load often comes from SNAT port races"
      fi
    fi
  fi
}

# -------------------------------------------------------------------------- firewall
check_firewall() {
  section "8. Firewall rules mentioning port $PORT"
  local rules="" src=""
  if have nft && nft list ruleset >/dev/null 2>&1; then
    src=nftables
    rules=$(nft list ruleset 2>/dev/null | grep -nE "(dport|sport)[^;]*\b${PORT}\b") || true
  elif have iptables-save && iptables-save >/dev/null 2>&1; then
    src=iptables
    rules=$(iptables-save 2>/dev/null | grep -nE -- "--(dport|sport|dports|sports) [^ ]*\b${PORT}\b") || true
  else
    warn "firewall ruleset not readable (needs root / CAP_NET_ADMIN, or no nft/iptables)" \
      "cloud firewalls (security groups, NACLs) and NetworkPolicies are not visible from the host anyway"
    return
  fi
  if [[ -z $rules ]]; then
    ok "$src: no rule references port $PORT (default policy applies)"
    return
  fi
  local blocking line
  blocking=$(grep -iE '\b(drop|reject)\b|-j (DROP|REJECT)' <<<"$rules") || true
  if [[ -n $blocking ]]; then
    warn "$src: DROP/REJECT rules reference port $PORT" "check that they do not match $TARGET_IP"
    while IFS= read -r line; do info "$line"; done <<<"$blocking"
  else
    ok "$src: $(wc -l <<<"$rules") rule(s) reference port $PORT, none drops or rejects"
  fi
}

# ------------------------------------------------------------------------ Diameter L7
check_diameter() {
  section "9. Diameter CER/CEA and DWR/DWA ($NETPROBE)"
  if ! have "$NETPROBE"; then
    warn "$NETPROBE not found in PATH" \
      "pip install -e . in the repo, or run it from the OCS image: kubectl exec <pod> -- ocs-netprobe HOST:PORT"
    return
  fi
  local peer=$HOST rc=0
  is_ipv6 "$HOST" && peer="[$HOST]"
  "$NETPROBE" "$peer:$PORT" --count 3 --timeout "$TIMEOUT_S" || rc=$?
  case $rc in
    0) ok "capabilities exchange and watchdog answered" ;;
    2) fail "netprobe: DNS failure" "see step 1" ;;
    3) fail "netprobe: TCP refused (RST)" "see step 3" ;;
    4) fail "netprobe: TCP timeout (filtered)" "see steps 3, 7 and 8" ;;
    5) fail "netprobe: CER failed (no CEA or Result-Code != 2001)" \
      "check Origin-Host/Realm accepted by the peer, Auth-Application-Id 4 advertised, 5010 NO_COMMON_APPLICATION, 3010 UNKNOWN_PEER" ;;
    6) fail "netprobe: DWR without DWA" \
      "peer accepted CER but its event loop does not answer: overload, stuck process, or one-way packet loss" ;;
    *) fail "netprobe exited with status $rc" ;;
  esac
}

main() {
  printf '%sDiameter network triage%s  target=%s:%s realm=%s  host=%s  %s\n' \
    "$C_BOLD" "$C_RST" "$HOST" "$PORT" "${REALM:-n/a}" "$(hostname 2>/dev/null || echo '?')" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  check_dns
  if [[ -z $TARGET_IP ]]; then
    section "Summary"
    fail "cannot continue without an address for $HOST"
    exit 1
  fi
  check_route
  check_tcp
  check_pmtu
  check_sockets
  check_kernel_counters
  check_conntrack
  check_firewall
  check_diameter

  section "Summary"
  printf '  %d OK, %d WARN, %d FAIL\n' "$N_OK" "$N_WARN" "$N_FAIL"
  printf '  next: docs/runbooks/network-triage.md\n'
  if ((N_FAIL > 0)); then exit 1; fi
  exit 0
}

main "$@"
