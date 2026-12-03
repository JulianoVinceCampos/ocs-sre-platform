#!/usr/bin/env bash
# diameter-capture.sh - bounded tcpdump capture of Diameter traffic for offline analysis.
#
# Usage: scripts/diameter-capture.sh [-i IFACE] [-p PORT] [-d SECONDS] [-o DIR]
#                                    [-C MB] [-W FILES] [-G SECONDS] [-f BPF]
#
#   -i IFACE    interface (default: any)
#   -p PORT     Diameter port (default: 3868); matches TCP and SCTP
#   -d SECONDS  total duration, 0 = until Ctrl-C (default: 300)
#   -o DIR      output directory (default: ./var/capture)
#   -C MB       ring buffer: size of each file in MB (default: 100)
#   -W FILES    ring buffer: number of files kept (default: 10, i.e. at most C*W MB on disk)
#   -G SECONDS  rotate by time instead of size: one file per period, strftime names,
#               capture stops after W files (tcpdump semantics; -C is then not used)
#   -f BPF      extra BPF expression ANDed with the port filter, e.g. "host 10.0.0.5"
#
# Captures contain subscriber identities in clear (Subscription-Id, User-Name, IMSI in
# 3GPP AVPs): personal data under LGPD. Files are created 0600, keep them on the host,
# delete them when the analysis is done and never attach raw captures to tickets.

set -Eeuo pipefail

readonly SCRIPT_NAME=${0##*/}
trap 'printf "%s: error at line %d: %s\n" "$SCRIPT_NAME" "$LINENO" "$BASH_COMMAND" >&2' ERR

IFACE=any
PORT=3868
DURATION=300
OUT_DIR=./var/capture
SIZE_MB=100
FILES=10
ROTATE_S=0
EXTRA_BPF=""

usage() {
  sed -n '2,15s/^# \{0,1\}//p' "$0" >&2
  exit 64
}

die() {
  printf '%s: %s\n' "$SCRIPT_NAME" "$1" >&2
  exit "${2:-1}"
}

is_uint() { [[ $1 =~ ^[0-9]{1,9}$ ]]; }
is_positive() { is_uint "$1" && ((10#$1 > 0)); }
is_port() { is_positive "$1" && ((10#$1 <= 65535)); }

while getopts ':i:p:d:o:C:W:G:f:h' opt; do
  case $opt in
    i) IFACE=$OPTARG ;;
    p) PORT=$OPTARG ;;
    d) DURATION=$OPTARG ;;
    o) OUT_DIR=$OPTARG ;;
    C) SIZE_MB=$OPTARG ;;
    W) FILES=$OPTARG ;;
    G) ROTATE_S=$OPTARG ;;
    f) EXTRA_BPF=$OPTARG ;;
    h) usage ;;
    :) die "option -$OPTARG requires an argument" 64 ;;
    *) die "unknown option -$OPTARG (see -h)" 64 ;;
  esac
done
shift $((OPTIND - 1))
(($# == 0)) || die "unexpected argument: $1 (see -h)" 64

is_port "$PORT" || die "invalid port: $PORT" 64
is_uint "$DURATION" || die "invalid duration: $DURATION" 64
is_positive "$SIZE_MB" || die "invalid file size: $SIZE_MB" 64
is_positive "$FILES" || die "invalid file count: $FILES" 64
is_uint "$ROTATE_S" || die "invalid rotation period: $ROTATE_S" 64
# Normalise (no leading zeros: bash arithmetic would read them as octal).
PORT=$((10#$PORT)) DURATION=$((10#$DURATION)) SIZE_MB=$((10#$SIZE_MB))
FILES=$((10#$FILES)) ROTATE_S=$((10#$ROTATE_S))

command -v tcpdump >/dev/null 2>&1 || die "tcpdump not found (apt install tcpdump / dnf install tcpdump)"
if ((DURATION > 0)); then
  command -v timeout >/dev/null 2>&1 || die "coreutils timeout not found; use -d 0 and stop with Ctrl-C"
fi
if [[ $IFACE != any ]] && command -v ip >/dev/null 2>&1; then
  ip link show dev "$IFACE" >/dev/null 2>&1 || die "interface not found: $IFACE"
fi
if ((EUID != 0)); then
  printf '%s: not root; tcpdump needs CAP_NET_RAW (and CAP_NET_ADMIN for -i any)\n' "$SCRIPT_NAME" >&2
fi

# `port N` without a protocol qualifier matches TCP, UDP and SCTP: Diameter runs over
# TCP or SCTP on 3868. The extra expression narrows it (peer, VLAN, ...).
BPF="port $PORT"
[[ -z $EXTRA_BPF ]] || BPF="($BPF) and ($EXTRA_BPF)"

umask 077
mkdir -p -- "$OUT_DIR"
OUT_DIR=$(cd -- "$OUT_DIR" && pwd)

# tcpdump drops privileges after opening the device and then writes (and rotates) files
# as that user, so the output directory must belong to it.
RUN_AS=${SUDO_USER:-$(id -un)}
if ((EUID == 0)) && [[ $RUN_AS != root ]]; then
  chown -- "$RUN_AS" "$OUT_DIR"
fi

HOST_TAG=$(hostname -s 2>/dev/null || echo host)
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

args=(
  -i "$IFACE"
  -s 0        # full packets: AVPs are needed, never truncate
  -n          # no name resolution (no DNS load, no delay)
  -U          # packet-buffered output: files are readable while capturing
  -B 8192     # 8 MiB kernel buffer, fewer drops at high TPS
  -Z "$RUN_AS"
)
if ((ROTATE_S > 0)); then
  # Time rotation: -W ends the capture after FILES files. -C is deliberately not combined
  # with -G: tcpdump then ignores -W and the disk usage becomes unbounded.
  pattern="$OUT_DIR/diameter-$HOST_TAG-%Y%m%dT%H%M%S.pcap"
  args+=(-G "$ROTATE_S" -W "$FILES" -w "$pattern")
  bound="$FILES files of ${ROTATE_S}s (stops after $((FILES * ROTATE_S))s)"
else
  pattern="$OUT_DIR/diameter-$HOST_TAG-$STAMP.pcap"
  args+=(-C "$SIZE_MB" -W "$FILES" -w "$pattern")
  bound="ring of $FILES x ${SIZE_MB} MB (oldest file overwritten)"
fi

printf 'Capturing Diameter on %s, filter "%s"\n' "$IFACE" "$BPF"
printf '  output   %s\n' "$pattern"
printf '  bound    %s\n' "$bound"
if ((DURATION > 0)); then
  printf '  duration %ss (Ctrl-C stops earlier)\n\n' "$DURATION"
else
  printf '  duration until Ctrl-C\n\n'
fi

rc=0
if ((DURATION > 0)); then
  # SIGINT lets tcpdump flush buffers and print its drop statistics.
  timeout --foreground --signal=INT --kill-after=10 "$DURATION" tcpdump "${args[@]}" "$BPF" || rc=$?
else
  tcpdump "${args[@]}" "$BPF" || rc=$?
fi
# 124: stopped by timeout (expected). 130: stopped by Ctrl-C (expected).
if ((rc != 0 && rc != 124 && rc != 130)); then
  die "tcpdump exited with status $rc" "$rc"
fi

cat <<EOF

Capture files in $OUT_DIR:
$(find "$OUT_DIR" -maxdepth 1 -type f -name "diameter-$HOST_TAG-*" -printf '  %f  %s bytes\n' 2>/dev/null | sort || true)

Analyse:
  # Diameter summary per file: commands, result codes, latency, slow/unanswered requests
  for f in $OUT_DIR/diameter-$HOST_TAG-*; do ocs-pcap "\$f" --top 5 --slow-ms 50; done

  # Merge the ring into one file in time order (Wireshark tools)
  mergecap -w $OUT_DIR/merged.pcapng $OUT_DIR/diameter-$HOST_TAG-*

  # Wireshark decodes only TCP/SCTP 3868 as Diameter by default; for another port use
  # Analyze > Decode As... (TCP port -> DIAMETER) or tshark -d as below.
  # Failed CCAs (Result-Code != 2001):
  tshark -r $OUT_DIR/merged.pcapng -d tcp.port==$PORT,diameter \\
    -Y 'diameter.cmd.code == 272 && diameter.flags.request == 0 && diameter.Result-Code != 2001' \\
    -T fields -e frame.time_epoch -e diameter.Session-Id -e diameter.CC-Request-Type -e diameter.Result-Code

  # Answer time per request (Diameter SRT statistics)
  tshark -r $OUT_DIR/merged.pcapng -d tcp.port==$PORT,diameter -q -z diameter,srt

Captures hold personal data (MSISDN/IMSI). Delete them after the analysis:
  rm -f -- $OUT_DIR/diameter-$HOST_TAG-* $OUT_DIR/merged.pcapng
EOF
