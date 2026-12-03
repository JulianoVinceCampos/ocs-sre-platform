"""`ocs-pcap`: what happened on the Diameter wire? Latency per command, result codes,
unanswered requests, retransmissions and slowest transactions from a pcap/pcapng.

    tcpdump -i any -s 0 -w gy.pcap 'tcp port 3868'   # or scripts/diameter-capture.sh
    ocs-pcap gy.pcap --slow-ms 50
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ocs.diameter import constants as c
from ocs.diameter.codec import Message
from ocs.tools.loadgen import summarize
from ocs.tools.pcap import extract_diameter

CC_SUFFIX = {1: "I", 2: "U", 3: "T", 4: "E"}


def label(msg: Message) -> str:
    if msg.command_code == c.Command.CREDIT_CONTROL:
        rt = msg.get("CC-Request-Type")
        suffix = CC_SUFFIX.get(int(rt), "?") if rt is not None else "?"
        return f"{'CCR' if msg.is_request else 'CCA'}-{suffix}"
    return msg.name


@dataclass
class _Pending:
    ts: float
    label: str
    session_id: str | None
    retransmit: bool


def analyze(
    path: str | Path, ports: set[int] | None = None, top: int = 5, slow_ms: float = 50.0
) -> dict[str, Any]:
    packets, stats = extract_diameter(path, ports)
    pending: dict[tuple[frozenset[tuple[str, int]], int], _Pending] = {}
    commands: Counter[str] = Counter()
    result_codes: Counter[str] = Counter()
    latencies: dict[str, list[float]] = defaultdict(list)
    transactions: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    origin_hosts: Counter[str] = Counter()
    retransmissions = 0
    orphans = 0

    for p in packets:
        msg = p.message
        name = label(msg)
        commands[name] += 1
        host = msg.get("Origin-Host")
        if host:
            origin_hosts[str(host)] += 1
        key = (frozenset({(p.src, p.sport), (p.dst, p.dport)}), msg.hop_by_hop)
        if msg.is_request:
            retransmissions += int(msg.is_retransmit)
            pending[key] = _Pending(p.ts, name, msg.session_id, msg.is_retransmit)
            continue
        rc = msg.result_code
        result_codes[str(rc)] += 1
        req = pending.pop(key, None)
        if req is None:
            orphans += 1
            continue
        ms = max(0.0, (p.ts - req.ts) * 1000)
        latencies[req.label].append(ms)
        tx = {
            "command": req.label,
            "session_id": req.session_id,
            "latency_ms": round(ms, 3),
            "result_code": rc,
        }
        transactions.append(tx)
        if rc not in (c.ResultCode.SUCCESS, None):
            errors.append(tx)

    duration = (
        (stats.last_ts - stats.first_ts) if stats.first_ts is not None and stats.last_ts is not None else 0.0
    )
    slow = [t for t in transactions if t["latency_ms"] >= slow_ms]
    return {
        "capture": {
            "file": str(path),
            "packets": stats.packets,
            "tcp_segments": stats.tcp_segments,
            "duration_s": round(duration, 3),
        },
        "diameter": {
            "messages": stats.messages,
            "decode_errors": stats.decode_errors,
            "tcp_gaps": stats.gaps,
            "resync_bytes": stats.resync_bytes,
            "retransmissions": retransmissions,
            "unanswered": len(pending),
            "answers_without_request": orphans,
            "rate_per_s": round(stats.messages / duration, 1) if duration else 0.0,
        },
        "commands": dict(sorted(commands.items())),
        "result_codes": dict(result_codes.most_common()),
        "latency_ms": summarize(latencies),
        "slow_transactions": {"threshold_ms": slow_ms, "count": len(slow)},
        "slowest": sorted(transactions, key=lambda t: t["latency_ms"], reverse=True)[:top],
        "errors": errors[:top],
        "unanswered_sample": [
            {"command": v.label, "session_id": v.session_id} for v in list(pending.values())[:top]
        ],
        "origin_hosts": dict(origin_hosts.most_common()),
    }


def render(report: dict[str, Any]) -> str:
    cap, dia = report["capture"], report["diameter"]
    out = [
        f"capture  {cap['file']}: {cap['packets']} packets, "
        f"{cap['tcp_segments']} on Diameter ports, {cap['duration_s']}s",
        f"diameter {dia['messages']} messages ({dia['rate_per_s']}/s), "
        f"decode errors {dia['decode_errors']}, tcp gaps {dia['tcp_gaps']}, "
        f"retransmissions {dia['retransmissions']}, unanswered {dia['unanswered']}",
        "",
        "commands      " + ", ".join(f"{k}={v}" for k, v in report["commands"].items()),
        "result codes  " + ", ".join(f"{k}={v}" for k, v in report["result_codes"].items()),
        "peers         " + ", ".join(report["origin_hosts"]),
        "",
        f"{'request':<8}{'count':>8}{'p50 ms':>10}{'p95 ms':>10}{'p99 ms':>10}{'max ms':>10}",
    ]
    for name, s in report["latency_ms"].items():
        out.append(
            f"{name:<8}{s['count']:>8}{s['p50']:>10.2f}{s['p95']:>10.2f}{s['p99']:>10.2f}{s['max']:>10.2f}"
        )
    slow = report["slow_transactions"]
    out.append(f"\nslow (>= {slow['threshold_ms']} ms): {slow['count']}")
    for t in report["slowest"]:
        out.append(f"  {t['latency_ms']:>9.2f} ms  {t['command']}  rc={t['result_code']}  {t['session_id']}")
    if report["errors"]:
        out.append("non-2001 answers:")
        for t in report["errors"]:
            out.append(f"  rc={t['result_code']}  {t['command']}  {t['session_id']}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ocs-pcap", description="Analyze Diameter traffic in a pcap/pcapng file")
    p.add_argument("file")
    p.add_argument("--port", type=int, action="append", help="Diameter TCP port(s), default 3868")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--slow-ms", type=float, default=50.0)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    report = analyze(a.file, set(a.port) if a.port else None, a.top, a.slow_ms)
    print(json.dumps(report, indent=2, default=str) if a.json else render(report))


if __name__ == "__main__":
    main()
