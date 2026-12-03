"""The whole platform in one process, for the web console and free container hosts.

    background traffic ─┐
    PGW/SMF simulator ──┼─ Gy/Diameter ─> DRA ─┬─> ocs-a ─┐
    load test (pcap) ───┘                      └─> ocs-b ─┴─ shared balance store (the "database")
    5G SMF simulator ──── Nchf HTTP/JSON ─────────> ocs-a

Every component is the real one (same classes the Kubernetes deployment runs); only the
process boundary is different. SLIs are measured at the edge (the DRA), where the client sees
them, so a crashed node shows up as failed requests exactly as it would in production.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import tempfile
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from ocs import __version__
from ocs.charging.cdr import LedgerWriter
from ocs.charging.models import MICROS_PER_UNIT, BucketKind, SubscriberStatus, utc_now
from ocs.charging.seed import SYNTHETIC_MSISDN_START, money, provision_memory_store
from ocs.demo.live import (
    PENALTY_S,
    REFERENCE_ANNUAL_REVENUE_BRL,
    TIME_LIMIT_S,
    Challenge,
    IncidentTracker,
    Viewers,
    at_scale_brl_per_min,
)
from ocs.diameter import constants as c
from ocs.diameter.codec import Message, avp, to_tree
from ocs.diameter.peer import (
    LocalIdentity,
    PeerConnection,
    PeerError,
    build_ccr_base,
    connect,
    new_session_id,
)
from ocs.dra.proxy import Dra, DraSettings
from ocs.server import OcsNode, OcsSettings
from ocs.sre import slo as slo_math
from ocs.store.memory import InMemoryStore
from ocs.tools.diameter_pcap import analyze
from ocs.tools.loadgen import LoadConfig, LoadGenerator, _ps_info, _subscription

log = logging.getLogger("ocs.demo")

BAD_CODES = {5012, 5031}
SLOW_MS = 50.0


def is_bad(rc: int | None) -> bool:
    """Contract SLI: protocol errors (3xxx), 5012, 5031 and transport failures are bad;
    4010/4012 are correct business answers and count as good."""
    return rc is None or rc == 0 or 3000 <= rc < 4000 or rc in BAD_CODES


def brl(micros: int | float) -> float:
    return round(micros / MICROS_PER_UNIT, 6)


class ChallengeBusy(RuntimeError):
    """The action conflicts with the on-call challenge in progress (HTTP 409)."""


def _subscriber(msg: Message) -> str | None:
    for sub in msg.find_all("Subscription-Id"):
        data = sub.get("Subscription-Id-Data")
        if data:
            return str(data)
    return None


def _largest_first(totals: dict[str, float]) -> list[tuple[str, float]]:
    """Like Counter.most_common(), for float totals (stable for ties)."""
    return sorted(totals.items(), key=lambda kv: kv[1], reverse=True)


# ---------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------
@dataclass
class DemoSettings:
    host: str = "0.0.0.0"  # noqa: S104 - containers listen on all interfaces  # nosec B104
    port: int = 8000
    data_dir: str = field(default_factory=lambda: str(Path(tempfile.gettempdir()) / "ocs-demo"))
    dra_listen: str = "0.0.0.0:3868"
    node_listen: tuple[str, str] = ("127.0.0.1:3871", "127.0.0.1:3872")
    nchf_listen: str = "127.0.0.1:8080"
    admin_ports: tuple[int, int, int] | None = (9301, 9302, 9300)  # ocs-a, ocs-b, dra
    tariff_file: str = "config/tariffs.toml"
    subscribers_file: str = "config/subscribers.toml"
    synthetic: int = 300
    traffic_sps: float = 3.0  # background data/SMS sessions started per second
    think_time: float = 2.0
    validity_time: int = 60  # short, so a crashed node's reservations are reclaimed live
    repo_url: str = "https://github.com/JulianoVinceCampos/ocs-sre-platform"
    autoheal_s: int = 600  # a public demo heals itself this long after the last chaos action (0 = never)

    @classmethod
    def from_env(cls) -> DemoSettings:
        env = os.environ.get
        admin = env("OCS_DEMO_ADMIN", "9301,9302,9300").strip()
        ports = tuple(int(p) for p in admin.split(",")) if admin and admin != "off" else None
        defaults = cls()
        return cls(
            host=env("HOST", defaults.host),
            port=int(env("PORT", "8000")),
            data_dir=env("OCS_DEMO_DATA", defaults.data_dir),
            dra_listen=env("OCS_DEMO_DIAMETER", "0.0.0.0:3868"),
            admin_ports=ports if ports and len(ports) == 3 else None,
            tariff_file=env("OCS_TARIFF_FILE", "config/tariffs.toml"),
            subscribers_file=env("OCS_SUBSCRIBERS_FILE", "config/subscribers.toml"),
            synthetic=int(env("OCS_DEMO_SYNTHETIC", "300")),
            traffic_sps=float(env("OCS_DEMO_TRAFFIC", "3")),
            repo_url=env("OCS_DEMO_REPO_URL", defaults.repo_url).rstrip("/"),
            autoheal_s=int(env("OCS_DEMO_AUTOHEAL", str(defaults.autoheal_s))),
        )


# ---------------------------------------------------------------------------------------
# Edge SLI recorder: one bucket per second, ten minutes of history
# ---------------------------------------------------------------------------------------
SUBSCRIBER_CAP = 1000  # distinct subscribers remembered per second
SUBSCRIBER_HORIZON = 120  # seconds of per-subscriber history kept (memory stays bounded under load)


class _Second:
    __slots__ = (
        "affected",
        "bad",
        "by_node",
        "by_node_bad",
        "by_node_slow",
        "by_rc",
        "count",
        "lat",
        "revenue",
        "seen",
        "slow",
        "subs",
        "t",
    )

    def __init__(self, t: int) -> None:
        self.t = t
        self.count = self.bad = self.slow = self.seen = 0
        self.lat: list[float] = []
        self.by_node: Counter[str] = Counter()
        self.by_node_bad: Counter[str] = Counter()
        self.by_node_slow: Counter[str] = Counter()
        self.by_rc: Counter[str] = Counter()
        self.revenue = 0
        self.subs: set[str] | None = set()  # subscribers seen this second
        self.affected: set[str] | None = set()  # subscribers with a failed or slow CCR this second


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


class EdgeRecorder:
    RESERVOIR = 256

    def __init__(self, horizon: int = 900, clock: Callable[[], float] = time.time) -> None:
        self.buckets: deque[_Second] = deque(maxlen=horizon)
        self.clock = clock
        self.totals: Counter[str] = Counter()

    def _current(self) -> _Second:
        t = int(self.clock())
        if not self.buckets or self.buckets[-1].t != t:
            self.buckets.append(_Second(t))
            if len(self.buckets) > SUBSCRIBER_HORIZON:
                old = self.buckets[-SUBSCRIBER_HORIZON - 1]
                old.subs = old.affected = None
        return self.buckets[-1]

    def record(self, rc: int | None, ms: float, node: str, subscriber: str | None = None) -> None:
        s = self._current()
        s.count += 1
        bad = is_bad(rc)
        slow = ms > SLOW_MS
        s.bad += bad
        s.slow += slow
        s.seen += 1
        if bad:
            s.by_node_bad[node] += 1
        if slow:
            s.by_node_slow[node] += 1
        if subscriber:
            if s.subs is not None and len(s.subs) < SUBSCRIBER_CAP:
                s.subs.add(subscriber)
            if (bad or slow) and s.affected is not None and len(s.affected) < SUBSCRIBER_CAP:
                s.affected.add(subscriber)
        if len(s.lat) < self.RESERVOIR:
            s.lat.append(ms)
        else:  # reservoir sampling keeps percentiles honest at any rate
            j = random.randrange(s.seen)
            if j < self.RESERVOIR:
                s.lat[j] = ms
        s.by_node[node] += 1
        s.by_rc[str(rc or "transport")] += 1
        self.totals["count"] += 1
        self.totals["bad"] += bad
        self.totals["slow"] += ms > SLOW_MS

    def add_revenue(self, micros: int) -> None:
        self._current().revenue += micros

    def _since(self, seconds: float) -> list[_Second]:
        cutoff = self.clock() - seconds
        return [b for b in self.buckets if b.t > cutoff]

    def window(self, seconds: float, *, latency: bool = True, subscribers: bool = True) -> dict[str, Any]:
        """Aggregate of the last `seconds`. Percentiles sort every latency sample and the
        subscriber counts union sets, so callers that only need counts turn them off."""
        rows = self._since(seconds)
        lat = [x for b in rows for x in b.lat] if latency else []
        by_node: Counter[str] = Counter()
        node_bad: Counter[str] = Counter()
        node_slow: Counter[str] = Counter()
        by_rc: Counter[str] = Counter()
        subs: set[str] = set()
        affected: set[str] = set()
        for b in rows:
            by_node.update(b.by_node)
            node_bad.update(b.by_node_bad)
            node_slow.update(b.by_node_slow)
            by_rc.update(b.by_rc)
            if subscribers:
                subs |= b.subs or set()
                affected |= b.affected or set()
        count = sum(b.count for b in rows)
        return {
            "seconds": seconds,
            "count": count,
            "bad": sum(b.bad for b in rows),
            "slow": sum(b.slow for b in rows),
            "tps": round(count / seconds, 2) if seconds else 0.0,
            "p50_ms": round(_pct(lat, 50), 2),
            "p95_ms": round(_pct(lat, 95), 2),
            "p99_ms": round(_pct(lat, 99), 2),
            "by_node": dict(by_node),
            "by_node_bad": dict(node_bad),
            "by_node_slow": dict(node_slow),
            "by_result_code": dict(by_rc.most_common()),
            "revenue_micros": sum(b.revenue for b in rows),
            "subscribers": len(subs),
            "affected_subscribers": len(affected),
        }

    def completed(self, seconds: int) -> list[_Second]:
        """The buckets of the last `seconds` fully counted seconds, newest first."""
        now = int(self.clock())
        out = []
        for b in reversed(self.buckets):
            if b.t >= now:
                continue
            if b.t < now - seconds:
                break
            out.append(b)
        return out

    def series(self, seconds: int) -> list[dict[str, Any]]:
        """One point per *completed* second. The current second is still being counted and
        would always plot as a drop at the right edge of the chart."""
        now = int(self.clock())
        index = {b.t: b for b in self.buckets}
        out = []
        for t in range(now - seconds, now):
            b = index.get(t)
            out.append(
                {
                    "t": t,
                    "tps": b.count if b else 0,
                    "errors": b.bad if b else 0,
                    "slow": b.slow if b else 0,
                    "p99": round(_pct(b.lat, 99), 2) if b and b.lat else None,
                    "revenue": brl(b.revenue) if b else 0.0,
                }
            )
        return out


# ---------------------------------------------------------------------------------------
# Interactive simulator (a PGW/SMF driven by the user, one CCR per click)
# ---------------------------------------------------------------------------------------
SERVICES: dict[str, dict[str, Any]] = {
    "data": {"rg": 100, "unit": "bytes", "context": c.SERVICE_CONTEXT_PS, "label": "Internet"},
    "social": {"rg": 101, "unit": "bytes", "context": c.SERVICE_CONTEXT_PS, "label": "Redes sociais"},
    "selfcare": {
        "rg": 999,
        "unit": "bytes",
        "context": c.SERVICE_CONTEXT_PS,
        "label": "App da operadora (zero-rating)",
    },
    "voice": {"rg": 300, "unit": "seconds", "context": c.SERVICE_CONTEXT_IMS, "label": "Voz VoLTE"},
}
LOCATIONS = {"home": "00101", "national": "72405", "mercosul": "72201", "world": "310260"}
UNIT_AVP = {"bytes": "CC-Total-Octets", "seconds": "CC-Time", "events": "CC-Service-Specific-Units"}


def _band_instant(when: str, now: datetime) -> datetime | None:
    """Fixed instants for the tariff bands (Brazil has no DST): Monday 10:00 and Saturday 15:00 BRT."""
    if when == "peak":
        monday = now - timedelta(days=now.weekday())
        return monday.replace(hour=13, minute=0, second=0, microsecond=0)
    if when == "offpeak":
        saturday = now - timedelta(days=(now.weekday() - 5) % 7)
        return saturday.replace(hour=18, minute=0, second=0, microsecond=0)
    return None


@dataclass
class SimSession:
    id: str
    msisdn: str
    service: str
    location: str
    when: str
    number: int = 0
    granted: int = 0
    used_total: int = 0
    ocs_host: str | None = None
    final_unit: bool = False
    closed: bool = False
    created: float = field(default_factory=time.time)
    steps: list[dict[str, Any]] = field(default_factory=list)

    @property
    def spec(self) -> dict[str, Any]:
        return SERVICES[self.service]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "msisdn": self.msisdn,
            "service": self.service,
            "service_label": self.spec["label"],
            "rating_group": self.spec["rg"],
            "unit": self.spec["unit"],
            "location": self.location,
            "plmn": LOCATIONS[self.location],
            "when": self.when,
            "request_number": self.number,
            "granted": self.granted,
            "used_total": self.used_total,
            "ocs": self.ocs_host,
            "final_unit": self.final_unit,
            "closed": self.closed,
            "steps": len(self.steps),
        }


def describe_answer(ans: Message) -> dict[str, Any]:
    rc = ans.result_code
    mscc = ans.find("Multiple-Services-Credit-Control")
    out: dict[str, Any] = {
        "result_code": rc,
        "result": _rc_name(rc),
        "ocs": ans.get("Origin-Host"),
        "error_message": ans.get("Error-Message"),
    }
    if mscc is not None:
        gsu = mscc.find("Granted-Service-Unit")
        granted = 0
        if gsu is not None:
            granted = int(
                gsu.get("CC-Total-Octets") or gsu.get("CC-Time") or gsu.get("CC-Service-Specific-Units") or 0
            )
        mrc = mscc.get("Result-Code")
        ttc = mscc.get("Tariff-Time-Change")
        out.update(
            {
                "mscc_result_code": mrc,
                "mscc_result": _rc_name(mrc),
                "granted": granted,
                "validity_time": mscc.get("Validity-Time"),
                "final_unit": mscc.find("Final-Unit-Indication") is not None,
                "quota_threshold": mscc.get("Volume-Quota-Threshold") or mscc.get("Time-Quota-Threshold"),
                "tariff_time_change": ttc.isoformat() if isinstance(ttc, datetime) else None,
            }
        )
    cost = ans.find("Cost-Information")
    if cost is not None:
        uv = cost.find("Unit-Value")
        if uv is not None:
            out["cost_brl"] = int(uv.get("Value-Digits") or 0) * 10 ** int(uv.get("Exponent") or 0)
    cbr = ans.get("Check-Balance-Result")
    if cbr is not None:
        out["check_balance"] = getattr(cbr, "name", str(cbr))
    return out


def _rc_name(rc: Any) -> str | None:
    if rc is None:
        return None
    try:
        return c.ResultCode(int(rc)).name
    except ValueError:
        return str(rc)


# ---------------------------------------------------------------------------------------
# Platform
# ---------------------------------------------------------------------------------------
class DemoPlatform:
    def __init__(self, settings: DemoSettings) -> None:
        self.settings = settings
        self.started_at = time.time()
        self.data = _writable_dir(Path(settings.data_dir))
        self.last_chaos = 0.0
        self.recorder = EdgeRecorder()
        self.ledger_ring: deque[dict[str, Any]] = deque(maxlen=4000)
        self.cdr_ring: deque[dict[str, Any]] = deque(maxlen=2000)
        self.events: deque[dict[str, Any]] = deque(maxlen=60)
        self.sim_sessions: dict[str, SimSession] = {}
        self.load_state: dict[str, Any] = {"status": "idle"}
        self.traffic_sps = settings.traffic_sps
        self._tasks: list[asyncio.Task[Any]] = []
        self._load_task: asyncio.Task[None] | None = None
        self._sim_conn: PeerConnection | None = None
        self._sim_lock = asyncio.Lock()
        self._event_seq = 0
        self._memo: dict[str, tuple[float, Any]] = {}
        self.incidents = IncidentTracker()
        self.viewers = Viewers()
        self.challenge: Challenge | None = None
        self._challenge_seq = 0
        self.leaderboard: list[dict[str, Any]] = []
        self.pulse: dict[str, Any] = {}
        self.pulse_frame = b""
        self._pulse_event = asyncio.Event()

        self.ledger = LedgerWriter(self.data / "ledger", "store")
        self._tee(self.ledger, self.ledger_ring)
        self.store = InMemoryStore(ledger_sink=self.ledger)
        self.subscriber_count = provision_memory_store(
            self.store, utc_now(), settings.subscribers_file, settings.synthetic
        )
        self.nodes: dict[str, OcsNode] = {}
        for i, name in enumerate(("ocs-a", "ocs-b")):
            admin = f"0.0.0.0:{settings.admin_ports[i]}" if settings.admin_ports else ""
            node = OcsNode(
                OcsSettings(
                    origin_host=f"{name}.ocs.lab",
                    diameter_listen=settings.node_listen[i],
                    http_listen=settings.nchf_listen if name == "ocs-a" else "",
                    admin_listen=admin,
                    tariff_file=settings.tariff_file,
                    subscribers_file=settings.subscribers_file,
                    data_dir=str(self.data),
                    validity_time=settings.validity_time,
                    drain_seconds=3.0,
                    housekeeping_interval=2.0,
                ),
                store=self.store,
            )
            if node.ocs.cdr is None:  # every demo node is built with a CDR writer
                raise RuntimeError("demo OCS node started without a CDR writer")
            self._tee(node.ocs.cdr, self.cdr_ring)
            self._tee_revenue(node)
            self.nodes[name] = node
        self.plan = self.nodes["ocs-a"].plan
        dra_admin = f"0.0.0.0:{settings.admin_ports[2]}" if settings.admin_ports else ""
        self.dra = Dra(
            DraSettings(
                origin_host="dra-1.ocs.lab",
                listen=settings.dra_listen,
                admin_listen=dra_admin,
                upstreams=list(settings.node_listen),
                discovery_interval=1.0,
                watchdog_interval=3.0,
                request_timeout=2.0,
            )
        )
        self._instrument_dra()
        self.pgw = LocalIdentity("pgw-console.client.lab", "client.lab")

    # ----------------------------------------------------------------------------- wiring
    @staticmethod
    def _tee(writer: Any, ring: deque[dict[str, Any]]) -> None:
        original = writer.write_many

        def write_many(records: list[dict[str, Any]]) -> None:
            original(records)
            ring.extend(records)

        writer.write_many = write_many

    def _tee_revenue(self, node: OcsNode) -> None:
        original = node.metrics.on_charge
        recorder = self.recorder

        def on_charge(service: str, zone: str, micros: int, units: int, unit: Any) -> None:
            original(service, zone, micros, units, unit)
            if micros:
                recorder.add_revenue(micros)

        node.metrics.on_charge = on_charge  # type: ignore[method-assign]

    def _instrument_dra(self) -> None:
        original = self.dra.route
        recorder = self.recorder

        async def route(msg: Message, client: PeerConnection) -> Message:
            started = time.perf_counter()
            answer = await original(msg, client)
            if msg.command_code == c.Command.CREDIT_CONTROL:
                recorder.record(
                    answer.result_code,
                    (time.perf_counter() - started) * 1000,
                    str(answer.get("Origin-Host") or "dra"),
                    _subscriber(msg),
                )
            return answer

        self.dra.route = route  # type: ignore[method-assign]

    def event(self, kind: str, text: str, actor: str | None = None) -> None:
        """One line in the console's event feed (and in the log). `actor` is the anonymous
        nickname of the visitor who did it, so everyone watching sees who broke what."""
        self._event_seq += 1
        self.events.appendleft(
            {"id": self._event_seq, "t": time.time(), "kind": kind, "text": text, "actor": actor}
        )
        ctx: dict[str, Any] = {"event": f"demo.{kind}"}
        if actor:
            ctx["actor"] = actor
        log.info(text, extra={"ctx": ctx})

    def _act(self, kind: str, text: str, actor: str | None) -> None:
        """A chaos action: published to the feed and kept on the incident timeline."""
        self.event("chaos", text, actor)
        self.incidents.note(time.time(), kind, text, actor)

    # ----------------------------------------------------------------------------- life
    async def start(self) -> None:
        for node in self.nodes.values():
            await node.start()
        await self.dra.start()
        for _ in range(100):
            if sum(1 for u in self.dra.upstreams.values() if u.is_open) == len(self.nodes):
                break
            await asyncio.sleep(0.05)
        self._tasks += [
            asyncio.create_task(self._traffic_loop(), name="demo-traffic"),
            asyncio.create_task(self._maintenance_loop(), name="demo-maintenance"),
            asyncio.create_task(self._live_loop(), name="demo-live"),
        ]
        self.event("info", f"plataforma iniciada: 2 nós OCS, DRA, {self.subscriber_count} assinantes")
        self._live_tick()

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._load_task:
            self._load_task.cancel()
        if self._sim_conn:
            await self._sim_conn.close()
        await self.dra.stop()
        for node in self.nodes.values():
            if node.ready:
                await node.stop(drain=False)
            node.ocs.close()
        self.ledger.close()

    @property
    def dra_target(self) -> str:
        return f"127.0.0.1:{self.dra.port}"

    async def _traffic_loop(self) -> None:
        """Poisson arrivals of short data sessions and SMS over synthetic subscribers."""
        cfg = LoadConfig(
            target=self.dra_target,
            updates=2,
            usage_bytes=1_500_000,
            sms_ratio=0.2,
            roaming_ratio=0.1,
            msisdn_start=SYNTHETIC_MSISDN_START,
            subscribers=max(1, self.settings.synthetic),
            origin_host="pgw-bg.client.lab",
            think_time=self.settings.think_time,
            timeout=3.0,
        )
        gen = LoadGenerator(cfg)
        conn: PeerConnection | None = None
        inflight: set[asyncio.Task[None]] = set()
        backoff = 0.5
        last_reset = time.monotonic()
        while True:
            if self.traffic_sps <= 0 or self.settings.synthetic <= 0:
                await asyncio.sleep(0.5)
                continue
            if conn is None or not conn.is_open:
                try:
                    conn = await connect("127.0.0.1", self.dra.port, gen.identity, request_timeout=3.0)
                    backoff = 0.5
                except (OSError, PeerError, TimeoutError):
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 5)
                    continue
            if len(inflight) < 400:
                msisdn = str(SYNTHETIC_MSISDN_START + random.randrange(self.settings.synthetic))
                coro = (
                    gen.sms(conn, msisdn)
                    if random.random() < cfg.sms_ratio
                    else gen.data_session(conn, msisdn)
                )
                task = asyncio.create_task(coro)
                inflight.add(task)
                task.add_done_callback(inflight.discard)
            if time.monotonic() - last_reset > 30:  # the generator keeps per-request stats; drop them
                gen.latencies.clear()
                gen.codes.clear()
                last_reset = time.monotonic()
            await asyncio.sleep(random.expovariate(self.traffic_sps))

    async def _maintenance_loop(self) -> None:
        """Keeps a long-running public demo healthy: recharge drained synthetic subscribers
        (an automatic top-up, as a real prepaid base gets) and prune old CDR/ledger files."""
        while True:
            await asyncio.sleep(20)
            try:
                low = money("2.00")
                recharged = 0
                for sid in self.store.subscriber_ids():
                    if not sid.startswith(str(SYNTHETIC_MSISDN_START)[:7]):
                        continue
                    acct = self.store.load(sid)
                    if acct.money_available(utc_now()) < low:
                        self.nodes["ocs-a"].ocs.abmf.topup(sid, money("20.00"), "auto-topup")
                        recharged += 1
                if recharged:
                    who = "1 assinante sintético" if recharged == 1 else f"{recharged} assinantes sintéticos"
                    self.event("info", f"recarga automática de {who}")
                cutoff = time.time() - 3 * 3600
                for folder in ("cdr", "ledger"):
                    for f in (self.data / folder).glob("*.jsonl"):
                        if f.stat().st_mtime < cutoff:
                            f.unlink(missing_ok=True)
                await self._autoheal()
            except Exception:
                log.exception("demo maintenance failed")

    async def _autoheal(self) -> None:
        """A visitor may crash both nodes and leave; the next one should find a working demo."""
        limit = self.settings.autoheal_s
        if not limit or not self.last_chaos or time.time() - self.last_chaos < limit:
            return
        if self.challenge is not None and self.challenge.running:
            return  # the challenge has its own time limit
        broken = [
            name
            for name, n in self.nodes.items()
            if not n.ready or n.gy.fault_delay or n.gy.fault_error_ratio
        ]
        for name in broken:
            await self.chaos(name, "heal", actor="auto-cura")
        self.last_chaos = 0.0
        if broken:
            self.event("info", f"auto-cura após {limit // 60} min sem ações de caos: {', '.join(broken)}")

    # ----------------------------------------------------------------------------- read models
    def overview(self) -> dict[str, Any]:
        w10 = self.recorder.window(10, subscribers=False)
        w60 = self.recorder.window(60, subscribers=False)
        hidden = self.challenge is not None and self.challenge.running
        revenue = sum(n.metrics.charged.total() for n in self.nodes.values())
        by_zone: defaultdict[str, float] = defaultdict(float)
        by_service: defaultdict[str, float] = defaultdict(float)
        for n in self.nodes.values():
            for labels, v in n.metrics.charged.items():
                by_zone[labels["zone"]] += v
                by_service[labels["service"]] += v
        nodes = []
        for name, n in self.nodes.items():
            host = n.settings.origin_host
            ccr = w10["by_node"].get(host, 0)
            nodes.append(
                {
                    "name": name,
                    "origin_host": host,
                    "up": n.ready,
                    "active_sessions": n.ocs.active_sessions if n.ready else 0,
                    "peers": sum(1 for p in n.peers if p.is_open),
                    "requests": n.metrics.diameter_requests.total(),
                    "cdrs": n.metrics.cdrs.total(),
                    # During the on-call challenge the injected fault is a secret: the symptoms
                    # (error and slow ratios per node, as an engineer would see them) stay visible.
                    "fault_delay_ms": None if hidden else round(n.gy.fault_delay * 1000),
                    "fault_error_pct": None if hidden else round(n.gy.fault_error_ratio * 100, 1),
                    "fault_hidden": hidden,
                    "ccr_10s": ccr,
                    "err_pct_10s": round(100 * w10["by_node_bad"].get(host, 0) / ccr, 1) if ccr else 0.0,
                    "slow_pct_10s": round(100 * w10["by_node_slow"].get(host, 0) / ccr, 1) if ccr else 0.0,
                    "admin_port": n.http_ports.get("admin") if n.ready else None,
                }
            )
        success = 100.0 * (1 - w60["bad"] / w60["count"]) if w60["count"] else 100.0
        return {
            "version": __version__,
            "uptime_s": round(time.time() - self.started_at),
            "kpi": {
                "tps": w10["tps"],
                "success_pct": round(success, 3),
                "p50_ms": w60["p50_ms"],
                "p99_ms": w60["p99_ms"],
                "active_sessions": sum(x["active_sessions"] for x in nodes),
                "active_reservations": self.store.active_reservations(),
                "revenue_brl": brl(revenue),
                "cdrs": sum(x["cdrs"] for x in nodes),
                "subscribers": len(self.store),
                "expired_reservations": sum(
                    n.metrics.reservations_expired.total() for n in self.nodes.values()
                ),
                "failovers": self.dra.m_failovers.total(),
            },
            "by_node_60s": w60["by_node"],
            "result_codes_60s": w60["by_result_code"],
            "revenue_by_zone": {k: brl(v) for k, v in _largest_first(by_zone)},
            "revenue_by_service": {k: brl(v) for k, v in _largest_first(by_service)},
            "nodes": nodes,
            "dra": {
                "origin_host": self.dra.identity.origin_host,
                "port": self.dra.port,
                "upstreams": self.dra.snapshot(),
                "clients": sum(1 for cl in self.dra.clients if cl.is_open),
            },
            "traffic_sps": self.traffic_sps,
            "load": {k: v for k, v in self.load_state.items() if k in ("status", "done", "total")},
            "challenge": self.challenge.public(time.time()) if self.challenge else None,
            "events": list(self.events)[:15],
        }

    def series(self, seconds: int = 120) -> list[dict[str, Any]]:
        return self.recorder.series(max(10, min(seconds, 600)))

    def _account_summary(self, sid: str) -> dict[str, Any]:
        acct = self.store.load(sid)
        now = utc_now()
        totals: Counter[str] = Counter()
        for b in acct.buckets.values():
            if b.is_valid(now):
                totals[b.kind.value] += b.available
        return {
            "msisdn": sid,
            "imsi": acct.subscriber.imsi,
            "status": acct.subscriber.status.value,
            "plan": acct.subscriber.tariff_plan,
            "demo": not sid.startswith(str(SYNTHETIC_MSISDN_START)[:7]),
            "balance_brl": brl(totals["MONETARY"]),
            "data_mib": round(totals["DATA"] / 1048576, 1),
            "voice_min": round(totals["VOICE"] / 60, 1),
            "sms": totals["SMS"],
            "reservations": len(acct.reservations),
        }

    def subscribers(self, query: str = "", limit: int = 30) -> dict[str, Any]:
        ids = self.store.subscriber_ids()
        demo = [i for i in ids if not i.startswith(str(SYNTHETIC_MSISDN_START)[:7])]
        rest = [i for i in ids if i not in set(demo)]
        ordered = [i for i in demo + rest if query in i] if query else demo + rest
        return {
            "total": len(ids),
            "matches": len(ordered),
            "items": [self._account_summary(i) for i in ordered[: max(1, min(limit, 100))]],
        }

    def subscriber(self, sid: str) -> dict[str, Any] | None:
        found = self.store.find_subscriber(sid)
        if found is None:
            return None
        sid = found.id
        acct = self.store.load(sid)
        now = utc_now()
        buckets = []
        for b in sorted(acct.buckets.values(), key=lambda x: (x.priority, x.id)):
            buckets.append(
                {
                    "id": b.id,
                    "kind": b.kind.value,
                    "amount": b.amount,
                    "reserved": b.reserved,
                    "available": b.available,
                    "display": _fmt_units(b.kind, b.available),
                    "reserved_display": _fmt_units(b.kind, b.reserved),
                    "rating_groups": sorted(b.rating_groups) if b.rating_groups else None,
                    "priority": b.priority,
                    "expires_at": b.expires_at.isoformat() if b.expires_at else None,
                    "valid": b.is_valid(now),
                }
            )
        reservations = [
            {
                "id": r.id,
                "session_id": r.session_id,
                "rating_group": r.rating_group,
                "unit": r.unit.value,
                "granted": r.granted,
                "expires_in_s": round((r.expires_at - now).total_seconds()),
                "allocations": [
                    {"bucket": a.bucket_id, "units": a.units, "service_units": a.service_units}
                    for a in r.allocations
                ],
            }
            for r in acct.reservations.values()
        ]
        ledger = [e for e in reversed(self.ledger_ring) if e.get("subscriber_id") == sid][:40]
        cdrs = [e for e in reversed(self.cdr_ring) if e.get("subscriber_id") == sid][:20]
        return {
            **self._account_summary(sid),
            "version": acct.version,
            "buckets": buckets,
            "active_reservations": reservations,
            "ledger": ledger,
            "cdrs": cdrs,
        }

    def topup(self, sid: str, amount_brl: float) -> dict[str, Any]:
        if not 0 < amount_brl <= 500:
            raise ValueError("valor de recarga entre R$ 0,01 e R$ 500,00")
        new_balance = self.nodes["ocs-a"].ocs.abmf.topup(
            sid, money(f"{amount_brl:.2f}"), f"console-{int(time.time())}"
        )
        self.event("info", f"recarga de R$ {amount_brl:.2f} para {_mask(sid)}")
        return {"msisdn": sid, "main_balance_brl": brl(new_balance)}

    def set_status(self, sid: str, status: str) -> dict[str, Any]:
        st = SubscriberStatus(status)
        self.nodes["ocs-a"].ocs.abmf.set_status(sid, st)
        self.event("info", f"{_mask(sid)} agora {st.value}")
        return self._account_summary(sid)

    def catalog(self) -> dict[str, Any]:
        p = self.plan
        return {
            "plan": p.id,
            "currency": p.currency,
            "timezone": str(p.tz),
            "home_plmn": p.home_plmn,
            "quota_threshold_pct": p.quota_threshold_pct,
            "zones": [
                {"id": z.id, "plmns": sorted(z.plmns), "mccs": sorted(z.mccs), "default": z.default}
                for z in p.zones
            ],
            "bands": [
                {
                    "id": b.id,
                    "days": sorted(b.days),
                    "start": b.start.isoformat(),
                    "end": b.end.isoformat(),
                    "default": b.default,
                }
                for b in p.bands
            ],
            "services": [
                {
                    "id": s.id,
                    "unit": s.unit.value,
                    "rating_groups": sorted(s.rating_groups),
                    "default_grant": s.default_grant,
                    "max_grant": s.max_grant,
                    "initial_increment": s.initial_increment,
                    "increment": s.increment,
                    "price_unit": s.price_unit,
                    "prices": {k: float(v) for k, v in s.prices.items()},
                }
                for s in p.services
            ],
        }

    def cdrs(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(reversed(self.cdr_ring))[: max(1, min(limit, 500))]

    # ----------------------------------------------------------------------------- simulator
    async def _sim_connection(self) -> PeerConnection:
        async with self._sim_lock:
            if self._sim_conn is None or not self._sim_conn.is_open:
                self._sim_conn = await connect("127.0.0.1", self.dra.port, self.pgw, request_timeout=3.0)
            return self._sim_conn

    def _ccr(self, s: SimSession, rtype: c.CCRequestType, used: int | None, request: bool) -> Message:
        spec = s.spec
        dest = s.ocs_host if rtype is not c.CCRequestType.INITIAL_REQUEST else None
        msg = build_ccr_base(
            s.id, self.pgw, "ocs.lab", rtype, s.number, spec["context"], destination_host=dest
        )
        msg.append(_subscription(s.msisdn))
        ts = _band_instant(s.when, utc_now())
        if ts is not None:
            msg.add("Event-Timestamp", ts)
        msg.add("Multiple-Services-Indicator", 1)
        children = []
        if request:
            children.append(avp("Requested-Service-Unit", []))
        if used is not None:
            children.append(avp("Used-Service-Unit", [avp(UNIT_AVP[spec["unit"]], used)]))
        children.append(avp("Rating-Group", spec["rg"]))
        msg.append(avp("Multiple-Services-Credit-Control", children))
        msg.append(_ps_info(LOCATIONS[s.location]))
        if rtype is c.CCRequestType.TERMINATION_REQUEST:
            msg.add("Termination-Cause", c.TerminationCause.LOGOUT)
        return msg

    async def _exchange(self, label: str, msg: Message, msisdn: str) -> dict[str, Any]:
        conn = await self._sim_connection()
        started = time.perf_counter()
        try:
            ans = await conn.request(msg, timeout=3.0)
        except (TimeoutError, PeerError) as exc:
            return {"label": label, "error": f"{type(exc).__name__}: {exc}", "request": to_tree(msg)}
        ms = round((time.perf_counter() - started) * 1000, 2)
        info = describe_answer(ans)
        step = {
            "label": label,
            "ms": ms,
            "request": to_tree(msg),
            "answer": to_tree(ans),
            **info,
            "path": [self.pgw.origin_host, self.dra.identity.origin_host, info["ocs"]],
        }
        with contextlib.suppress(Exception):
            step["balance"] = self._account_summary(self.store.find_subscriber(msisdn).id)  # type: ignore[union-attr]
        return step

    async def sim_open(self, msisdn: str, service: str, location: str, when: str) -> dict[str, Any]:
        if service not in SERVICES or location not in LOCATIONS or when not in ("now", "peak", "offpeak"):
            raise ValueError("serviço, localização ou horário inválido")
        s = SimSession(new_session_id(self.pgw.origin_host), msisdn, service, location, when)
        step = await self._exchange(
            "CCR-I", self._ccr(s, c.CCRequestType.INITIAL_REQUEST, None, True), msisdn
        )
        s.number = 1
        s.steps.append(step)
        if (
            step.get("result_code") == c.ResultCode.SUCCESS
            and step.get("mscc_result_code") == c.ResultCode.SUCCESS
        ):
            s.ocs_host = step["ocs"]
            s.granted = step.get("granted", 0)
            s.final_unit = step.get("final_unit", False)
            self.sim_sessions[s.id] = s
            self._prune_sims()
        else:
            s.closed = True
        return {"session": s.to_dict(), "step": step}

    async def sim_update(self, sid: str, used: int | None, terminate: bool) -> dict[str, Any]:
        s = self.sim_sessions.get(sid)
        if s is None or s.closed:
            raise KeyError(sid)
        used = s.granted if used is None else max(0, int(used))
        rtype = c.CCRequestType.TERMINATION_REQUEST if terminate else c.CCRequestType.UPDATE_REQUEST
        label = "CCR-T" if terminate else "CCR-U"
        step = await self._exchange(label, self._ccr(s, rtype, used, not terminate), s.msisdn)
        s.number += 1
        s.used_total += used
        s.steps.append(step)
        if terminate or step.get("result_code") != c.ResultCode.SUCCESS:
            s.closed = True
        else:
            s.granted = step.get("granted", 0)
            s.final_unit = step.get("final_unit", False)
            if step.get("mscc_result_code") not in (None, c.ResultCode.SUCCESS):
                s.granted = 0
        return {"session": s.to_dict(), "step": step}

    def _prune_sims(self) -> None:
        cutoff = time.time() - 1800
        for sid in [k for k, v in self.sim_sessions.items() if v.closed or v.created < cutoff]:
            self.sim_sessions.pop(sid, None)
        while len(self.sim_sessions) > 200:
            self.sim_sessions.pop(next(iter(self.sim_sessions)))

    async def sim_event(self, msisdn: str, action: str, location: str = "home") -> dict[str, Any]:
        actions = {
            "sms": c.RequestedAction.DIRECT_DEBITING,
            "check": c.RequestedAction.CHECK_BALANCE,
            "price": c.RequestedAction.PRICE_ENQUIRY,
        }
        if action not in actions or location not in LOCATIONS:
            raise ValueError("ação ou localização inválida")
        sid = new_session_id("smsc-console.client.lab")
        msg = build_ccr_base(
            sid, self.pgw, "ocs.lab", c.CCRequestType.EVENT_REQUEST, 0, c.SERVICE_CONTEXT_SMS
        )
        msg.append(_subscription(msisdn))
        msg.add("Requested-Action", actions[action])
        msg.append(
            avp(
                "Multiple-Services-Credit-Control",
                [
                    avp("Requested-Service-Unit", [avp("CC-Service-Specific-Units", 1)]),
                    avp("Rating-Group", 400),
                ],
            )
        )
        msg.append(_ps_info(LOCATIONS[location]))
        return await self._exchange("CCR-E", msg, msisdn)

    async def sim_nchf(
        self, msisdn: str, operation: str, ref: str | None, used_bytes: int, seq: int
    ) -> dict[str, Any]:
        """5G SMF -> CHF over HTTP/JSON (TS 32.291), against the real Nchf endpoint of ocs-a."""
        sub = self.store.find_subscriber(msisdn)
        if sub is None:
            raise KeyError(msisdn)
        port = self.nodes["ocs-a"].http_ports.get("nchf")
        if not port or not self.nodes["ocs-a"].ready:
            raise RuntimeError("ocs-a está fora do ar: o Nchf roda nele")
        base = "/nchf-convergedcharging/v3/chargingdata"
        unit: dict[str, Any] = {"ratingGroup": 100}
        if operation != "release":
            unit["requestedUnit"] = {}
        if operation != "create":
            unit["usedUnitContainer"] = [{"totalVolume": used_bytes}]
        body = {
            "subscriberIdentifier": f"imsi-{sub.imsi}" if sub.imsi else f"msisdn-{sub.id}",
            "nfConsumerIdentification": {"nodeFunctionality": "SMF", "nFName": "smf-console"},
            "invocationTimeStamp": utc_now().isoformat(),
            "invocationSequenceNumber": seq,
            "multipleUnitUsage": [unit],
        }
        path = base if operation == "create" else f"{base}/{ref}/{operation}"
        started = time.perf_counter()
        status, headers, raw = await _http_post("127.0.0.1", port, path, body)
        ms = round((time.perf_counter() - started) * 1000, 2)
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = raw.decode(errors="replace")
        location = headers.get("location")
        return {
            "operation": operation,
            "method": "POST",
            "path": path,
            "status": status,
            "ms": ms,
            "request": body,
            "response": payload,
            "location": location,
            "ref": location.rsplit("/", 1)[-1] if location else ref,
        }

    # ----------------------------------------------------------------------------- load test
    def start_load(
        self, sessions: int, concurrency: int, roaming: float, sms: float, actor: str | None = None
    ) -> dict[str, Any]:
        if self._load_task and not self._load_task.done():
            raise RuntimeError("já existe um teste de carga em execução")
        sessions = max(10, min(int(sessions), 3000))
        concurrency = max(1, min(int(concurrency), 100))
        pcap = self.data / "loadtest.pcap"
        cfg = LoadConfig(
            target=self.dra_target,
            sessions=sessions,
            concurrency=concurrency,
            connections=2,
            updates=2,
            usage_bytes=1_000_000,
            sms_ratio=max(0.0, min(sms, 1.0)),
            roaming_ratio=max(0.0, min(roaming, 1.0)),
            msisdn_start=SYNTHETIC_MSISDN_START,
            subscribers=max(1, self.settings.synthetic),
            pcap=str(pcap),
            origin_host="pgw-loadtest.client.lab",
        )
        self.load_state = {
            "status": "running",
            "done": 0,
            "total": sessions,
            "started": time.time(),
            "config": {"sessions": sessions, "concurrency": concurrency, "roaming": roaming, "sms": sms},
        }

        def progress(done: int, total: int) -> None:
            self.load_state.update(done=done, total=total)

        async def run() -> None:
            try:
                report = await LoadGenerator(cfg, progress).run()
                self.load_state.update(status="analyzing", done=report.sessions, report=report.to_dict())
                analysis = await asyncio.to_thread(analyze, pcap)
                self.load_state.update(status="done", analysis=analysis, pcap_bytes=pcap.stat().st_size)
                self.event(
                    "load",
                    f"teste de carga: {report.requests} requisições, {report.tps} req/s, "
                    f"sucesso {report.success_ratio:.2%}",
                )
            except Exception as exc:
                log.exception("load test failed")
                self.load_state.update(status="failed", error=f"{type(exc).__name__}: {exc}")

        self._load_task = asyncio.create_task(run(), name="demo-load")
        self.event("load", f"teste de carga iniciado: {sessions} sessões, concorrência {concurrency}", actor)
        self._memo.clear()
        return self.load_state

    @property
    def pcap_path(self) -> Path:
        return self.data / "loadtest.pcap"

    # ----------------------------------------------------------------------------- chaos
    async def chaos(
        self, target: str, action: str, value: float | None = None, actor: str | None = None
    ) -> dict[str, Any]:
        node = self.nodes.get(target)
        if node is None:
            raise KeyError(target)
        if self.challenge is not None and self.challenge.running:
            return self._challenge_heal(self.challenge, target, action, actor or "Operador anônimo")
        self.last_chaos = time.time()
        self._memo.clear()
        if action == "crash":
            if node.ready:
                await node.stop(drain=False)
                self._act("fault", f"{target} derrubado (kill -9): conexões cortadas sem DPR", actor)
        elif action == "drain":
            if node.ready:
                self._act("fault", f"{target} em drenagem graciosa (SIGTERM): DPR enviado aos peers", actor)
                await node.stop(drain=True)
        elif action == "start":
            if not node.ready:
                await node.start()
                self._act("fix", f"{target} reiniciado; o DRA reconecta com backoff", actor)
        elif action == "latency":
            ms = max(0.0, min(float(value or 0), 1500.0))
            node.gy.fault_delay = ms / 1000
            if ms:
                self._act("fault", f"{target}: latência injetada de {ms:.0f} ms", actor)
            else:
                self._act("fix", f"{target}: latência normal", actor)
        elif action == "errors":
            pct = max(0.0, min(float(value or 0), 100.0))
            node.gy.fault_error_ratio = pct / 100
            if pct:
                self._act("fault", f"{target}: {pct:.0f}% das CCR respondidas com 5012", actor)
            else:
                self._act("fix", f"{target}: erros desligados", actor)
        elif action == "cut":
            ups = [
                u for u in self.dra.upstreams.values() if u.identity == node.settings.origin_host and u.conn
            ]
            for up in ups:
                await up.conn.abort("chaos: TCP connection reset")  # type: ignore[union-attr]
            self._act("fault", f"conexão TCP DRA→{target} resetada; o DRA reconecta sozinho", actor)
        elif action == "heal":
            node.gy.fault_delay = 0.0
            node.gy.fault_error_ratio = 0.0
            if not node.ready:
                await node.start()
            self._act("fix", f"{target}: todas as falhas removidas", actor)
        else:
            raise ValueError(f"ação desconhecida {action!r}")
        return self.overview()

    def set_traffic(self, sps: float, actor: str | None = None) -> float:
        if self.challenge is not None and self.challenge.running:
            raise ChallengeBusy("desafio do plantão em andamento: o tráfego de fundo fica fixo até o fim")
        self.traffic_sps = max(0.0, min(float(sps), 40.0))
        self._memo.clear()
        self.event("info", f"tráfego de fundo ajustado para {self.traffic_sps:g} sessões/s", actor)
        return self.traffic_sps

    # ----------------------------------------------------------------------------- on-call challenge
    def start_challenge(self, actor: str) -> dict[str, Any]:
        """Inject one hidden fault on a random node; the clock runs until someone heals it."""
        if self.challenge is not None and self.challenge.running:
            raise ChallengeBusy("já existe um desafio em andamento: ajude a resolver")
        broken = [
            n
            for n, node in self.nodes.items()
            if not node.ready or node.gy.fault_delay or node.gy.fault_error_ratio
        ]
        if broken:
            raise ChallengeBusy(
                "a plataforma já está com falha; cure os nós em Caos e carga antes de começar"
            )
        if self.traffic_sps < 3:
            self.traffic_sps = 3.0  # without traffic the fault would not show in the SLIs
        name = random.choice(sorted(self.nodes))
        node = self.nodes[name]
        if random.random() < 0.5:
            action, value = "errors", float(random.randrange(25, 61, 5))
            node.gy.fault_error_ratio = value / 100
        else:
            action, value = "latency", float(random.choice((150, 250, 400)))
            node.gy.fault_delay = value / 1000
        now = time.time()
        self._challenge_seq += 1
        self.challenge = Challenge(self._challenge_seq, actor, now, name, action, value)
        self.last_chaos = now
        self._memo.clear()
        self.event(
            "challenge",
            f"{actor} assumiu o plantão (desafio #{self._challenge_seq}): uma falha oculta foi injetada. "
            "Encontre o nó doente e cure-o.",
            actor,
        )
        self.incidents.note(now, "fault", "falha oculta injetada pelo desafio do plantão", actor)
        return self.challenge_view()

    def _challenge_heal(self, ch: Challenge, target: str, action: str, actor: str) -> dict[str, Any]:
        if action != "heal":
            raise ChallengeBusy("desafio do plantão em andamento: a única ação liberada é curar um nó")
        now = time.time()
        self._memo.clear()
        if target != ch.node:
            ch.mistakes += 1
            self.event(
                "challenge", f"{actor} curou o {target}, mas o problema não estava lá (+{PENALTY_S} s)", actor
            )
            self.incidents.note(now, "info", f"curou o {target}: nó errado", actor)
            return self.overview()
        node = self.nodes[target]
        node.gy.fault_delay = 0.0
        node.gy.fault_error_ratio = 0.0
        ch.status, ch.solved_by, ch.finished_at = "solved", actor, now
        score = ch.score(now)
        self.leaderboard.append(
            {
                "challenge": ch.id,
                "handle": actor,
                "seconds": round(ch.elapsed(now), 1),
                "mistakes": ch.mistakes,
                "score_s": round(score, 1),
                "fault": ch.fault_text,
                "node": target,
                "t": now,
            }
        )
        self.leaderboard = sorted(self.leaderboard, key=lambda e: e["score_s"])[:10]
        self.event(
            "challenge",
            f"{actor} resolveu o desafio #{ch.id} em {_ptbr(score)} s: {ch.fault_text} no {target}",
            actor,
        )
        self.incidents.note(now, "fix", f"curou o {target} ({ch.fault_text})", actor)
        return self.overview()

    def _expire_challenge(self, now: float) -> None:
        ch = self.challenge
        if ch is None or not ch.running or ch.elapsed(now) < TIME_LIMIT_S:
            return
        node = self.nodes[ch.node]
        node.gy.fault_delay = 0.0
        node.gy.fault_error_ratio = 0.0
        ch.status, ch.finished_at = "expired", now
        self._memo.clear()
        self.event(
            "challenge",
            f"desafio #{ch.id} expirou em {TIME_LIMIT_S // 60} min: a falha era {ch.fault_text} no {ch.node} "
            "e foi removida",
        )
        self.incidents.note(now, "fix", "desafio expirou: falha removida automaticamente", "auto-cura")

    def challenge_view(self) -> dict[str, Any]:
        now = time.time()
        return {
            "challenge": self.challenge.public(now) if self.challenge else None,
            "leaderboard": self.leaderboard,
            "penalty_s": PENALTY_S,
            "time_limit_s": TIME_LIMIT_S,
        }

    # ----------------------------------------------------------------------------- live
    def memo(self, key: str, ttl: float, fn: Callable[[], Any]) -> Any:
        """Read models are shared by every open console: compute each at most once per `ttl`.
        Actions that change the platform clear the cache."""
        now = time.monotonic()
        hit = self._memo.get(key)
        if hit is not None and now - hit[0] < ttl:
            return hit[1]
        value = fn()
        self._memo[key] = (now, value)
        return value

    @staticmethod
    def _revenue_per_ccr(w: dict[str, Any]) -> float:
        good = w["count"] - w["bad"]
        return float(w["revenue_micros"]) / good if good > 0 else 0.0

    def impact(self, revenue_per_ccr: float | None = None) -> dict[str, Any]:
        """The last minute of edge SLIs in money and customers. Revenue at risk is an estimate:
        failed CCRs times the average revenue of a successful CCR over the last 10 minutes."""
        if revenue_per_ccr is None:
            revenue_per_ccr = self._revenue_per_ccr(
                self.recorder.window(600, latency=False, subscribers=False)
            )
        w = self.recorder.window(60, latency=False)
        bad_ratio = w["bad"] / w["count"] if w["count"] else 0.0
        return {
            "window_s": 60,
            "ccr": w["count"],
            "failed_ccr": w["bad"],
            "slow_ccr": w["slow"],
            "success_pct": round(100 * (1 - bad_ratio), 3),
            "revenue_per_min_brl": round(brl(w["revenue_micros"]), 2),
            "revenue_at_risk_per_min_brl": round(brl(w["bad"] * revenue_per_ccr), 2),
            "revenue_at_risk_pct": round(100 * bad_ratio, 2),
            "affected_subscribers": w["affected_subscribers"],
            "active_subscribers": w["subscribers"],
            "at_scale_brl_per_min": at_scale_brl_per_min(bad_ratio),
            "reference_annual_revenue_brl": REFERENCE_ANNUAL_REVENUE_BRL,
        }

    def incidents_view(self) -> dict[str, Any]:
        return self.incidents.snapshot(time.time())

    async def _live_loop(self) -> None:
        """Once per second, just after the second boundary: incidents, business impact and the
        frame pushed to every open console."""
        while True:
            await asyncio.sleep(1.05 - time.time() % 1)
            try:
                self._live_tick()
            except Exception:
                log.exception("demo live tick failed")

    def _live_tick(self) -> None:
        now = time.time()
        self._expire_challenge(now)
        slo = self.slo()
        revenue_per_ccr = self._revenue_per_ccr(self.recorder.window(600, latency=False, subscribers=False))
        w5 = self.recorder.window(5, latency=False, subscribers=False)
        running = self.challenge.id if self.challenge is not None and self.challenge.running else None
        seconds = self.recorder.completed(6)
        for kind, text in self.incidents.observe(now, seconds, w5, slo["firing"], revenue_per_ccr, running):
            self.event(kind, text)
        self.pulse = self._build_pulse(now, slo, revenue_per_ccr)
        self.pulse_frame = b"data: " + json.dumps(self.pulse, separators=(",", ":")).encode() + b"\n\n"
        done, self._pulse_event = self._pulse_event, asyncio.Event()
        done.set()

    async def wait_pulse(self, timeout: float) -> bool:
        """Wait for the next frame; False on timeout (the caller sends a keep-alive)."""
        try:
            await asyncio.wait_for(self._pulse_event.wait(), timeout)
        except TimeoutError:
            return False
        return True

    def _build_pulse(self, now: float, slo: dict[str, Any], revenue_per_ccr: float) -> dict[str, Any]:
        w10 = self.recorder.window(10, subscribers=False)
        impact = self.impact(revenue_per_ccr)
        firing = slo["firing"]
        last = self.incidents.history[-1] if self.incidents.history else None
        return {
            "t": round(now, 3),
            "viewers": self.viewers.online,
            "kpi": {"tps": w10["tps"], "success_pct": impact["success_pct"], "p99_ms": w10["p99_ms"]},
            "health": {
                "nodes_up": sum(1 for n in self.nodes.values() if n.ready),
                "nodes": len(self.nodes),
                "degraded": any(n.gy.fault_delay or n.gy.fault_error_ratio for n in self.nodes.values()),
                "alerts": len(firing),
                "pages": sum(1 for a in firing if a["severity"] == "page"),
                "alert_names": sorted({str(a["alert"]) for a in firing}),
            },
            "impact": impact,
            "incident": self.incidents.current.to_dict(now) if self.incidents.current else None,
            "last_incident": last.to_dict(now) if last else None,
            "incident_stats": self.incidents.stats(),
            "challenge": self.challenge.public(now) if self.challenge else None,
            "events": list(self.events)[:12],
        }

    # ----------------------------------------------------------------------------- SLO
    DEMO_ALERTS = (
        slo_math.BurnAlert("60s", "5s", 14.4, "page"),
        slo_math.BurnAlert("180s", "15s", 6.0, "page"),
        slo_math.BurnAlert("600s", "60s", 1.0, "ticket"),
    )
    SLOS = (("ccr-availability", 99.95, "bad"), ("ccr-latency", 99.0, "slow"))
    ALERT_NAMES: ClassVar[dict[tuple[str, str], tuple[str, str]]] = {
        ("ccr-availability", "page"): ("OCSAvailabilityBudgetBurnFast", "ocs-slo-burn.md"),
        ("ccr-availability", "ticket"): ("OCSAvailabilityBudgetBurnSlow", "ocs-slo-burn.md"),
        ("ccr-latency", "page"): ("OCSLatencyBudgetBurnFast", "ocs-high-latency.md"),
        ("ccr-latency", "ticket"): ("OCSLatencyBudgetBurnSlow", "ocs-high-latency.md"),
    }

    def slo(self) -> dict[str, Any]:
        windows = {
            w: self.recorder.window(int(w[:-1]), latency=False, subscribers=False)
            for a in self.DEMO_ALERTS
            for w in (a.long, a.short)
        }
        full = self.recorder.window(600, latency=False, subscribers=False)
        out_slos = []
        firing: list[dict[str, Any]] = []
        for name, objective, key in self.SLOS:
            burns = {
                w: slo_math.burn_rate(agg[key] / agg["count"], objective)
                for w, agg in windows.items()
                if agg["count"]
            }
            alerts = slo_math.evaluate_burn_alerts(burns, list(self.DEMO_ALERTS))
            total = full["count"]
            budget = slo_math.error_budget(objective, total - full[key], total) if total else None
            out_slos.append(
                {
                    "slo": name,
                    "objective_pct": objective,
                    "window": "600s",
                    "sli_pct": budget["sli_pct"] if budget else None,
                    "budget_remaining": budget["budget_remaining"] if budget else None,
                    "bad_events": full[key],
                    "total_events": total,
                    "burn_rates": {k: round(v, 2) for k, v in burns.items()},
                    "alerts": alerts,
                }
            )
            for a in alerts:
                if not a["firing"]:
                    continue
                alert, runbook = self.ALERT_NAMES[(name, a["severity"])]
                long_part = f"{_ptbr(a['long_burn'])}\u00d7 em {a['long']}"  # \u00d7 = multiplication sign
                short_part = f"{_ptbr(a['short_burn'])}\u00d7 em {a['short']}"
                detail = f"burn {long_part} e {short_part}"
                same = next((f for f in firing if f["alert"] == alert), None)
                if same:  # two window pairs share one alert name, as in the Prometheus rules
                    same["detail"] += f" · {detail}"
                    continue
                firing.append(
                    {
                        "alert": alert,
                        "severity": a["severity"],
                        "slo": name,
                        "detail": detail,
                        "runbook": f"{self.settings.repo_url}/blob/main/docs/runbooks/{runbook}",
                    }
                )
        # Symptom alerts that do not come from the SLO math.
        rb = f"{self.settings.repo_url}/blob/main/docs/runbooks"
        for name, n in self.nodes.items():
            if not n.ready:
                firing.append(
                    {
                        "alert": "OCSNotReady",
                        "severity": "ticket",
                        "slo": None,
                        "detail": f"{name} fora do ar",
                        "runbook": f"{rb}/ocs-slo-burn.md",
                    }
                )
        down = [u for u in self.dra.snapshot() if not u["up"]]
        if down:
            sev = "page" if len(down) == len(self.nodes) else "ticket"
            alert = "DRANoUpstreamAvailable" if sev == "page" else "DRAUpstreamDown"
            firing.append(
                {
                    "alert": alert,
                    "severity": sev,
                    "slo": None,
                    "detail": ", ".join(str(u["name"]) for u in down) + " sem conexão Diameter",
                    "runbook": f"{rb}/diameter-peer-down.md",
                }
            )
        return {
            "note": "janelas comprimidas para a demonstração: 30 dias → 10 min, 1 h → 60 s, 5 min → 5 s; "
            "mesma matemática de burn rate multi-janela das regras do Prometheus",
            "slos": out_slos,
            "firing": firing,
        }

    def budget_calc(
        self, objective: float, good: float, total: float, window_days: float, elapsed_days: float | None
    ) -> dict[str, Any]:
        return slo_math.error_budget(objective, good, total, window_days, elapsed_days)


def _mask(msisdn: str) -> str:
    return msisdn[:4] + "*" * max(0, len(msisdn) - 8) + msisdn[-4:] if len(msisdn) > 8 else msisdn


def _writable_dir(preferred: Path) -> Path:
    """The configured data dir, or a temp dir when the platform runs the image under another UID.

    Hugging Face Spaces (UID 1000) and OpenShift (random UID) cannot write to /app/var, which
    belongs to UID 10001. The demo keeps nothing worth persisting, so a temp dir is fine.
    """
    for candidate in (preferred, Path(tempfile.gettempdir()) / "ocs-demo"):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-test"
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as exc:
            log.warning("data dir %s is not writable (%s)", candidate, exc)
            continue
        return candidate
    raise RuntimeError(f"no writable data dir (tried {preferred} and the temp dir)")


def _ptbr(value: float, digits: int = 1) -> str:
    """1234.5 -> '1.234,5' (the console is in pt-BR)."""
    return f"{value:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_units(kind: BucketKind, amount: int) -> str:
    if kind is BucketKind.MONETARY:
        return f"R$ {amount / MICROS_PER_UNIT:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if kind is BucketKind.DATA:
        text = f"{amount / 1073741824:.2f} GiB" if amount >= 1073741824 else f"{amount / 1048576:.1f} MiB"
        return text.replace(".", ",")
    if kind is BucketKind.VOICE:
        return f"{amount // 60} min {amount % 60:02d} s"
    return f"{amount} SMS"


async def _http_post(
    host: str, port: int, path: str, payload: dict[str, Any]
) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 3)
    try:
        body = json.dumps(payload).encode()
        writer.write(
            f"POST {path} HTTP/1.1\r\nHost: {host}:{port}\r\nContent-Type: application/json\r\n"
            f"Accept: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()
    head, _, rest = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:] if ":" in ln)}
    return int(lines[0].split()[1]), headers, rest
