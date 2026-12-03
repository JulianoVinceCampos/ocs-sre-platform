"""`ocs-loadgen`: Gy traffic generator that behaves like a PGW/PCEF and an SMSC.

Data sessions: CCR-I -> N x CCR-U (reports usage, asks for more) -> CCR-T, honoring
Final-Unit-Indication and 4012 like a real PCEF, and pinning Destination-Host to the OCS
that answered CCR-I. SMS: one CCR-EVENT with Requested-Action DIRECT_DEBITING.
Optionally records every message it sends/receives into a pcap ("virtual tap").
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from ocs.diameter import constants as c
from ocs.diameter.codec import Message, avp
from ocs.diameter.peer import (
    LocalIdentity,
    PeerConnection,
    PeerError,
    build_ccr_base,
    connect,
    new_session_id,
)
from ocs.server import split_hostport
from ocs.tools.pcap import PcapWriter


@dataclass
class LoadConfig:
    target: str = "127.0.0.1:3868"
    sessions: int = 200
    concurrency: int = 20
    connections: int = 2
    updates: int = 3
    usage_bytes: int = 2_000_000
    sms_ratio: float = 0.2
    roaming_ratio: float = 0.0
    msisdn_start: int = 5511991000000
    subscribers: int = 1000
    pcap: str | None = None
    origin_host: str = "pgw-sim.client.lab"
    origin_realm: str = "client.lab"
    destination_realm: str = "ocs.lab"
    timeout: float = 3.0
    seed: int | None = None
    think_time: float = 0.0  # mean seconds between CCR-I/U/T of one session (0 = back to back)


@dataclass
class LoadReport:
    sessions: int = 0
    requests: int = 0
    duration_s: float = 0.0
    tps: float = 0.0
    result_codes: dict[str, int] = field(default_factory=dict)
    latency_ms: dict[str, dict[str, float]] = field(default_factory=dict)
    transport_errors: int = 0
    final_unit: int = 0
    credit_limit: int = 0
    pcap: str | None = None

    @property
    def success_ratio(self) -> float:
        ok = sum(v for k, v in self.result_codes.items() if k.startswith(("2", "4")))
        return ok / self.requests if self.requests else 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["success_ratio"] = round(self.success_ratio, 6)
        return d


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    k = (len(sorted_values) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def summarize(latencies: dict[str, list[float]]) -> dict[str, dict[str, float]]:
    out = {}
    for name, values in sorted(latencies.items()):
        v = sorted(values)
        out[name] = {
            "count": len(v),
            "p50": round(percentile(v, 50), 3),
            "p95": round(percentile(v, 95), 3),
            "p99": round(percentile(v, 99), 3),
            "max": round(v[-1], 3) if v else 0.0,
        }
    return out


class _Tap:
    """Records traffic of client connections into a pcap with realistic addressing."""

    def __init__(self, path: str) -> None:
        self.writer = PcapWriter(path)
        self._flows: dict[int, tuple[tuple[str, int], tuple[str, int]]] = {}

    def __call__(self, conn: PeerConnection, data: bytes, outbound: bool) -> None:
        flow = self._flows.get(id(conn))
        now = time.time()
        if flow is None:
            client = ("10.10.0.10", 40000 + len(self._flows))  # PGW-C side
            server = ("10.20.0.10", 3868)  # DRA / OCS side
            flow = (client, server)
            self._flows[id(conn)] = flow
            self.writer.handshake(now, client, server)
        client, server = flow
        if outbound:
            self.writer.data(now, client, server, data)
        else:
            self.writer.data(now, server, client, data)

    def close(self) -> None:
        self.writer.close()


def _subscription(msisdn: str) -> Any:
    return avp(
        "Subscription-Id",
        [
            avp("Subscription-Id-Type", c.SubscriptionIdType.END_USER_E164),
            avp("Subscription-Id-Data", msisdn),
        ],
    )


def _ps_info(plmn: str) -> Any:
    return avp("Service-Information", [avp("PS-Information", [avp("3GPP-SGSN-MCC-MNC", plmn)])])


class LoadGenerator:
    def __init__(self, cfg: LoadConfig, progress: Callable[[int, int], None] | None = None) -> None:
        self.cfg = cfg
        self.progress = progress
        self.rng = random.Random(cfg.seed)
        self.identity = LocalIdentity(origin_host=cfg.origin_host, origin_realm=cfg.origin_realm)
        self.latencies: dict[str, list[float]] = defaultdict(list)
        self.codes: Counter[str] = Counter()
        self.transport_errors = 0
        self.final_unit = 0
        self.credit_limit = 0
        self.completed = 0
        self.requests = 0
        self.tap = _Tap(cfg.pcap) if cfg.pcap else None
        self.stopped = False

    async def _request(self, conn: PeerConnection, msg: Message, label: str) -> Message | None:
        started = time.perf_counter()
        try:
            ans = await conn.request(msg, timeout=self.cfg.timeout)
        except (TimeoutError, PeerError):
            self.requests += 1
            self.transport_errors += 1
            self.codes["transport"] += 1
            return None
        self.requests += 1
        self.latencies[label].append((time.perf_counter() - started) * 1000)
        rc = ans.result_code or 0
        self.codes[str(rc)] += 1
        return ans

    def _plmn(self) -> str:
        if self.rng.random() < self.cfg.roaming_ratio:
            return self.rng.choice(["72405", "72201", "74801", "310260"])
        return "00101"

    async def data_session(self, conn: PeerConnection, msisdn: str) -> None:
        cfg = self.cfg
        sid = new_session_id(cfg.origin_host)
        plmn = self._plmn()
        rg = self.rng.choice([100, 100, 100, 101])

        def ccr(
            rtype: c.CCRequestType, number: int, used: int | None, request: bool, dest: str | None
        ) -> Message:
            msg = build_ccr_base(
                sid, self.identity, cfg.destination_realm, rtype, number, destination_host=dest
            )
            msg.append(_subscription(msisdn))
            msg.add("Multiple-Services-Indicator", 1)
            children = []
            if request:
                children.append(avp("Requested-Service-Unit", []))
            if used is not None:
                children.append(avp("Used-Service-Unit", [avp("CC-Total-Octets", used)]))
            children.append(avp("Rating-Group", rg))
            msg.append(avp("Multiple-Services-Credit-Control", children))
            msg.append(_ps_info(plmn))
            if rtype is c.CCRequestType.TERMINATION_REQUEST:
                msg.add("Termination-Cause", c.TerminationCause.LOGOUT)
            return msg

        ans = await self._request(conn, ccr(c.CCRequestType.INITIAL_REQUEST, 0, None, True, None), "CCR-I")
        if ans is None or ans.result_code != c.ResultCode.SUCCESS:
            self.credit_limit += int(bool(ans and ans.result_code == c.ResultCode.CREDIT_LIMIT_REACHED))
            return
        ocs_host = ans.get("Origin-Host")
        granted, final = self._grant(ans)
        number = 1
        for _ in range(cfg.updates):
            if final or granted == 0:
                break
            await self._think()
            used = min(granted, max(1, int(cfg.usage_bytes * self.rng.uniform(0.5, 1.5))))
            ans = await self._request(
                conn, ccr(c.CCRequestType.UPDATE_REQUEST, number, used, True, ocs_host), "CCR-U"
            )
            number += 1
            if ans is None:
                return
            granted, final = self._grant(ans)
        await self._think()
        used = min(granted, max(1, int(cfg.usage_bytes * self.rng.uniform(0.1, 1.0)))) if granted else 0
        await self._request(
            conn, ccr(c.CCRequestType.TERMINATION_REQUEST, number, used, False, ocs_host), "CCR-T"
        )

    async def _think(self) -> None:
        """Time between usage reports: keeps sessions (and their reservations) open like real UEs."""
        if self.cfg.think_time > 0:
            await asyncio.sleep(self.rng.uniform(0.5, 1.5) * self.cfg.think_time)

    def _grant(self, ans: Message) -> tuple[int, bool]:
        mscc = ans.find("Multiple-Services-Credit-Control")
        if mscc is None:
            return 0, True
        if mscc.get("Result-Code") == c.ResultCode.CREDIT_LIMIT_REACHED:
            self.credit_limit += 1
            return 0, True
        final = mscc.find("Final-Unit-Indication") is not None
        self.final_unit += int(final)
        gsu = mscc.find("Granted-Service-Unit")
        return (int(gsu.get("CC-Total-Octets", 0)) if gsu else 0), final

    async def sms(self, conn: PeerConnection, msisdn: str) -> None:
        sid = new_session_id(self.cfg.origin_host.replace("pgw", "smsc"))
        msg = build_ccr_base(
            sid,
            self.identity,
            self.cfg.destination_realm,
            c.CCRequestType.EVENT_REQUEST,
            0,
            c.SERVICE_CONTEXT_SMS,
        )
        msg.append(_subscription(msisdn))
        msg.add("Requested-Action", c.RequestedAction.DIRECT_DEBITING)
        msg.append(
            avp(
                "Multiple-Services-Credit-Control",
                [
                    avp("Requested-Service-Unit", [avp("CC-Service-Specific-Units", 1)]),
                    avp("Rating-Group", 400),
                ],
            )
        )
        msg.append(_ps_info(self._plmn()))
        await self._request(conn, msg, "CCR-E")

    async def run(self) -> LoadReport:
        cfg = self.cfg
        host, port = split_hostport(cfg.target, 3868)
        conns = [
            await connect(host, port, self.identity, request_timeout=cfg.timeout, tap=self.tap)
            for _ in range(max(1, cfg.connections))
        ]
        queue: asyncio.Queue[int] = asyncio.Queue()
        for i in range(cfg.sessions):
            queue.put_nowait(i)
        started = time.perf_counter()

        async def worker(wid: int) -> None:
            while not self.stopped:
                try:
                    i = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                conn = next((cn for cn in conns[wid % len(conns) :] + conns if cn.is_open), None)
                if conn is None:
                    self.transport_errors += 1
                    return
                msisdn = str(cfg.msisdn_start + self.rng.randrange(max(1, cfg.subscribers)))
                if self.rng.random() < cfg.sms_ratio:
                    await self.sms(conn, msisdn)
                else:
                    await self.data_session(conn, msisdn)
                self.completed += 1
                if self.progress and (self.completed % 10 == 0 or self.completed == cfg.sessions):
                    self.progress(self.completed, cfg.sessions)
                del i

        await asyncio.gather(*(worker(w) for w in range(max(1, cfg.concurrency))))
        elapsed = time.perf_counter() - started
        for conn in conns:
            await conn.close(c.DisconnectCause.REBOOTING)
        if self.tap:
            self.tap.close()
        return LoadReport(
            sessions=self.completed,
            requests=self.requests,
            duration_s=round(elapsed, 3),
            tps=round(self.requests / elapsed, 1) if elapsed else 0.0,
            result_codes=dict(self.codes.most_common()),
            latency_ms=summarize(self.latencies),
            transport_errors=self.transport_errors,
            final_unit=self.final_unit,
            credit_limit=self.credit_limit,
            pcap=cfg.pcap,
        )


def render_report(r: LoadReport) -> str:
    lines = [
        f"sessions={r.sessions} requests={r.requests} duration={r.duration_s}s throughput={r.tps} req/s "
        f"success={r.success_ratio:.4%} transport_errors={r.transport_errors}",
        f"final-unit grants={r.final_unit} credit-limit answers={r.credit_limit}",
        "",
        f"{'request':<8}{'count':>8}{'p50 ms':>10}{'p95 ms':>10}{'p99 ms':>10}{'max ms':>10}",
    ]
    for name, s in r.latency_ms.items():
        lines.append(
            f"{name:<8}{s['count']:>8}{s['p50']:>10.2f}{s['p95']:>10.2f}{s['p99']:>10.2f}{s['max']:>10.2f}"
        )
    lines.append("")
    lines.append("result codes: " + ", ".join(f"{k}={v}" for k, v in r.result_codes.items()))
    if r.pcap:
        lines.append(f"capture: {r.pcap} (analyze with: ocs-pcap {r.pcap})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ocs-loadgen", description=__doc__.splitlines()[0])
    p.add_argument("--target", required=True, help="HOST:PORT of the DRA or an OCS node")
    p.add_argument("--sessions", type=int, default=200)
    p.add_argument("--concurrency", type=int, default=20)
    p.add_argument("--connections", type=int, default=2)
    p.add_argument("--updates", type=int, default=3)
    p.add_argument("--usage-bytes", type=int, default=2_000_000)
    p.add_argument("--sms-ratio", type=float, default=0.2)
    p.add_argument("--roaming-ratio", type=float, default=0.0)
    p.add_argument("--msisdn-start", type=int, default=5511991000000)
    p.add_argument("--subscribers", type=int, default=1000)
    p.add_argument("--pcap")
    p.add_argument("--seed", type=int)
    p.add_argument("--think-time", type=float, default=0.0, help="mean seconds between usage reports")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    cfg = LoadConfig(
        target=a.target,
        sessions=a.sessions,
        concurrency=a.concurrency,
        connections=a.connections,
        updates=a.updates,
        usage_bytes=a.usage_bytes,
        sms_ratio=a.sms_ratio,
        roaming_ratio=a.roaming_ratio,
        msisdn_start=a.msisdn_start,
        subscribers=a.subscribers,
        pcap=a.pcap,
        seed=a.seed,
        think_time=a.think_time,
    )
    report = asyncio.run(LoadGenerator(cfg).run())
    print(json.dumps(report.to_dict(), indent=2) if a.json else render_report(report))
    if report.requests == 0 or report.success_ratio < 0.99:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
