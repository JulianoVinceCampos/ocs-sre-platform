"""`ocs-netprobe`: layered diagnosis of a Diameter peer, the way an on-call engineer would do
it by hand, but in one command and with an exit code a script can branch on.

    L3/DNS   resolve every A/AAAA record and time the lookup
    L4/TCP   connect to each address; tell RST (port closed, exit 3) from silence
             (packet dropped by a firewall / security group, exit 4)
    L7       CER/CEA (capabilities, exit 5), then N x DWR/DWA to measure the application
             round trip (exit 6 when the peer stops answering)

Exit 2 is a DNS failure; bad command-line arguments exit 64 (EX_USAGE), not argparse's 2.

On Linux it also reads the kernel's TCP_INFO for the connection (smoothed RTT, RTT variance,
retransmissions, MSS, congestion window): if the kernel RTT is low but DWR latency is high,
the problem is in the application, not in the network.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import statistics
import struct
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, NoReturn

from ocs.diameter import constants as c
from ocs.diameter.codec import Message
from ocs.diameter.peer import LocalIdentity, PeerConnection, PeerError
from ocs.server import split_hostport

EXIT_OK, EXIT_DNS, EXIT_REFUSED, EXIT_FILTERED, EXIT_CER, EXIT_DWR = 0, 2, 3, 4, 5, 6
EXIT_USAGE = 64  # sysexits EX_USAGE: argparse's default (2) would read as "DNS failure" in scripts
TCP_INFO = getattr(socket, "TCP_INFO", 11)
_TCP_INFO_FMT = "8B24I"  # struct tcp_info up to tcpi_total_retrans (linux/tcp.h)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


@dataclass
class ProbeResult:
    target: str
    exit_code: int = EXIT_OK
    verdict: str = ""
    dns_ms: float | None = None
    addresses: list[str] = field(default_factory=list)
    tcp: list[dict[str, Any]] = field(default_factory=list)
    connected_to: str | None = None
    cea: dict[str, Any] = field(default_factory=dict)
    dwr_rtt_ms: list[float] = field(default_factory=list)
    dwr_lost: int = 0
    tcp_info: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        if self.dwr_rtt_ms:
            rtts = sorted(self.dwr_rtt_ms)
            out["dwr_summary_ms"] = {
                "min": round(rtts[0], 3),
                "avg": round(statistics.fmean(rtts), 3),
                "max": round(rtts[-1], 3),
                "jitter": round(statistics.pstdev(rtts), 3),
            }
        return out


def read_tcp_info(sock: socket.socket | None) -> dict[str, Any]:
    if sock is None or not sys.platform.startswith("linux"):
        return {}
    try:
        raw = sock.getsockopt(socket.IPPROTO_TCP, TCP_INFO, struct.calcsize(_TCP_INFO_FMT))
        v = struct.unpack(_TCP_INFO_FMT, raw[: struct.calcsize(_TCP_INFO_FMT)])
    except (OSError, struct.error):
        return {}
    u32 = v[8:]
    return {
        "retransmits": v[2],
        "rto_ms": u32[0] / 1000,
        "snd_mss": u32[2],
        "rcv_mss": u32[3],
        "lost": u32[6],
        "pmtu": u32[13],
        "rtt_ms": u32[15] / 1000,
        "rttvar_ms": u32[16] / 1000,
        "snd_cwnd": u32[18],
        "total_retrans": u32[23],
    }


async def resolve(host: str, port: int, timeout: float) -> list[tuple[int, str]]:
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout)
    seen: list[tuple[int, str]] = []
    for family, _, _, _, sockaddr in infos:
        entry = (family, str(sockaddr[0]))
        if entry not in seen:
            seen.append(entry)
    return seen


async def tcp_connect(
    address: str, port: int, timeout: float
) -> tuple[str, float, tuple[asyncio.StreamReader, asyncio.StreamWriter] | None]:
    """Returns (status, ms, streams); status is ok | refused | timeout | unreachable."""
    started = time.perf_counter()
    try:
        streams = await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
        return "ok", (time.perf_counter() - started) * 1000, streams
    except ConnectionRefusedError:
        return "refused", (time.perf_counter() - started) * 1000, None
    except TimeoutError:
        return "timeout", timeout * 1000, None
    except OSError as exc:  # EHOSTUNREACH / ENETUNREACH: routing or ICMP-reject by a firewall
        return f"unreachable: {exc.strerror or exc}", (time.perf_counter() - started) * 1000, None


async def probe(
    target: str,
    *,
    count: int = 5,
    timeout: float = 3.0,
    interval: float = 0.2,
    origin_host: str = "netprobe.ocs.lab",
    origin_realm: str = "ocs.lab",
) -> ProbeResult:
    host, port = split_hostport(target, 3868)
    result = ProbeResult(target=f"{host}:{port}")

    # L3: name resolution ---------------------------------------------------------------
    started = time.perf_counter()
    try:
        addresses = await resolve(host, port, timeout)
    except (socket.gaierror, TimeoutError) as exc:
        result.exit_code, result.verdict = EXIT_DNS, f"DNS: cannot resolve {host!r} ({exc})"
        return result
    result.dns_ms = round((time.perf_counter() - started) * 1000, 3)
    result.addresses = [a for _, a in addresses]

    # L4: TCP to every address, keep the first that answers ----------------------------
    streams = None
    for _, address in addresses:
        status, ms, got = await tcp_connect(address, port, timeout)
        result.tcp.append({"address": address, "status": status, "ms": round(ms, 3)})
        if got is not None and streams is None:
            streams, result.connected_to = got, address
    if streams is None:
        statuses = {t["status"] for t in result.tcp}
        if statuses == {"refused"}:
            result.exit_code = EXIT_REFUSED
            result.verdict = "TCP: connection refused (RST) - host is up, nothing listening on the port"
        else:
            result.exit_code = EXIT_FILTERED
            result.verdict = (
                "TCP: no answer to SYN - dropped by firewall/security group/NACL, or no route to host"
            )
        return result

    reader, writer = streams
    sock = writer.get_extra_info("socket")
    if sock is not None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    identity = LocalIdentity(origin_host, origin_realm)
    conn = PeerConnection(
        reader, writer, identity, initiator=True, watchdog_interval=3600, request_timeout=timeout
    )

    # L7: capabilities exchange ---------------------------------------------------------
    started = time.perf_counter()
    try:
        await conn.start(cer_timeout=timeout)
    except PeerError as exc:
        result.exit_code, result.verdict = EXIT_CER, f"Diameter: {exc}"
        return result
    result.cea = {
        "ms": round((time.perf_counter() - started) * 1000, 3),
        "origin_host": conn.remote_host,
        "origin_realm": conn.remote_realm,
        "applications": sorted(conn.remote_applications),
        "supports_credit_control": c.Application.CREDIT_CONTROL in conn.remote_applications,
    }

    # L7: watchdog round trips ------------------------------------------------------------
    for i in range(count):
        dwr = Message.request(c.Command.DEVICE_WATCHDOG, proxiable=False)
        dwr.add("Origin-Host", identity.origin_host)
        dwr.add("Origin-Realm", identity.origin_realm)
        started = time.perf_counter()
        try:
            dwa = await conn.request(dwr, timeout=timeout)
            if dwa.result_code == c.ResultCode.SUCCESS:
                result.dwr_rtt_ms.append(round((time.perf_counter() - started) * 1000, 3))
            else:
                result.dwr_lost += 1
        except (TimeoutError, PeerError):
            result.dwr_lost += 1
        if i + 1 < count:
            await asyncio.sleep(interval)
    result.tcp_info = read_tcp_info(sock)
    await conn.close(timeout=timeout)

    if not result.dwr_rtt_ms:
        result.exit_code = EXIT_DWR
        result.verdict = "Diameter: CER ok but no DWA - peer application hung or overloaded"
    else:
        result.verdict = "OK"
        if not result.cea["supports_credit_control"]:
            result.verdict = "OK (warning: peer did not advertise Credit-Control, application id 4)"
    return result


def render(r: ProbeResult) -> str:
    d = r.to_dict()
    lines = [f"ocs-netprobe {r.target}"]
    if r.dns_ms is not None:
        lines.append(f"  [L3] DNS      {r.dns_ms:.1f} ms -> {', '.join(r.addresses)}")
    for t in r.tcp:
        lines.append(f"  [L4] TCP      {t['address']}: {t['status']} ({t['ms']:.1f} ms)")
    if r.cea:
        lines.append(
            f"  [L7] CER/CEA  {r.cea['ms']:.1f} ms, peer {r.cea['origin_host']} "
            f"realm {r.cea['origin_realm']} apps {r.cea['applications']}"
        )
    if "dwr_summary_ms" in d:
        s = d["dwr_summary_ms"]
        lines.append(
            f"  [L7] DWR/DWA  {len(r.dwr_rtt_ms)} ok, {r.dwr_lost} lost; min {s['min']} avg {s['avg']} "
            f"max {s['max']} jitter {s['jitter']} ms"
        )
    if r.tcp_info:
        t = r.tcp_info
        lines.append(
            f"  [kernel] srtt {t['rtt_ms']} ms rttvar {t['rttvar_ms']} ms, retrans {t['total_retrans']}, "
            f"mss {t['snd_mss']}, cwnd {t['snd_cwnd']}, pmtu {t['pmtu']}"
        )
    lines.append(f"  verdict: {r.verdict} (exit {r.exit_code})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    p = _Parser(prog="ocs-netprobe", description="L3/L4/L7 diagnosis of a Diameter peer")
    p.add_argument("target", help="HOST[:PORT], default port 3868")
    p.add_argument("--count", type=int, default=5, help="DWR round trips")
    p.add_argument("--timeout", type=float, default=3.0)
    p.add_argument("--origin-host", default="netprobe.ocs.lab")
    p.add_argument("--origin-realm", default="ocs.lab")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    result = asyncio.run(
        probe(
            a.target, count=a.count, timeout=a.timeout, origin_host=a.origin_host, origin_realm=a.origin_realm
        )
    )
    print(json.dumps(result.to_dict(), indent=2) if a.json else render(result))
    raise SystemExit(result.exit_code)


if __name__ == "__main__":
    main()
