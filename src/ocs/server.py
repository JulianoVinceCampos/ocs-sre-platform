"""`ocs-server`: one OCS node = Diameter Gy/Ro + Nchf HTTP + admin endpoints.

Lifecycle (what Kubernetes sees):
  start  -> load tariff plan (fails fast on bad config) -> open store -> listen -> ready
  SIGTERM-> not ready (/readyz 503, leaves the headless Service) -> stop accepting peers
         -> DPR to every peer (DRA fails over) -> drain in-flight requests -> exit 0
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
from dataclasses import dataclass, field
from pathlib import Path

from ocs import __version__
from ocs.charging.cdr import LedgerWriter
from ocs.charging.models import utc_now
from ocs.charging.rating import TariffPlan
from ocs.charging.seed import provision_memory_store
from ocs.charging.system import OnlineChargingSystem
from ocs.diameter import constants as c
from ocs.diameter.peer import LocalIdentity, PeerConnection, default_host_ip, serve
from ocs.interfaces.gy import GyApplication
from ocs.interfaces.nchf import NchfApplication
from ocs.observability.http import HttpServer, admin_routes
from ocs.observability.logging import setup_logging
from ocs.observability.metrics import Registry
from ocs.observability.ocs_metrics import OcsMetrics
from ocs.store.base import BalanceStore
from ocs.store.memory import InMemoryStore

log = logging.getLogger("ocs.server")


def split_hostport(value: str, default_port: int) -> tuple[str, int]:
    if not value:
        return "", 0
    host, _, port = value.rpartition(":")
    if not host:
        return value, default_port
    return host.strip("[]"), int(port)


@dataclass
class OcsSettings:
    origin_realm: str = "ocs.lab"
    origin_host: str = ""
    diameter_listen: str = "0.0.0.0:3868"
    http_listen: str = "0.0.0.0:8080"
    admin_listen: str = "0.0.0.0:9300"
    tariff_file: str = "config/tariffs.toml"
    subscribers_file: str = "config/subscribers.toml"
    seed_subscribers: int = 1000
    store: str = "memory"
    oracle_dsn: str = ""
    oracle_user: str = ""
    oracle_password: str = field(default="", repr=False)
    data_dir: str = "var"
    validity_time: int = 600
    drain_seconds: float = 10.0
    watchdog_interval: float = 30.0
    housekeeping_interval: float = 5.0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.origin_host:
            self.origin_host = f"{socket.gethostname().split('.')[0]}.{self.origin_realm}"

    @property
    def node(self) -> str:
        return self.origin_host.split(".")[0]

    @classmethod
    def from_env(cls) -> OcsSettings:
        env = os.environ.get
        return cls(
            origin_realm=env("OCS_ORIGIN_REALM", "ocs.lab"),
            origin_host=env("OCS_ORIGIN_HOST", ""),
            diameter_listen=env("OCS_DIAMETER_LISTEN", "0.0.0.0:3868"),
            http_listen=env("OCS_HTTP_LISTEN", "0.0.0.0:8080"),
            admin_listen=env("OCS_ADMIN_LISTEN", "0.0.0.0:9300"),
            tariff_file=env("OCS_TARIFF_FILE", "config/tariffs.toml"),
            subscribers_file=env("OCS_SUBSCRIBERS_FILE", "config/subscribers.toml"),
            seed_subscribers=int(env("OCS_SEED_SUBSCRIBERS", "1000")),
            store=env("OCS_STORE", "memory"),
            oracle_dsn=env("OCS_ORACLE_DSN", ""),
            oracle_user=env("OCS_ORACLE_USER", ""),
            oracle_password=env("OCS_ORACLE_PASSWORD", ""),
            data_dir=env("OCS_DATA_DIR", "var"),
            validity_time=int(env("OCS_VALIDITY_TIME", "600")),
            drain_seconds=float(env("OCS_DRAIN_SECONDS", "10")),
            watchdog_interval=float(env("OCS_WATCHDOG_INTERVAL", "30")),
            log_level=env("OCS_LOG_LEVEL", "INFO"),
        )


def build_store(settings: OcsSettings, ledger: LedgerWriter) -> BalanceStore:
    if settings.store == "oracle":
        from ocs.store.oracle import OracleStore  # noqa: PLC0415 - optional, imported lazily

        return OracleStore(settings.oracle_dsn, settings.oracle_user, settings.oracle_password)
    if settings.store != "memory":
        raise ValueError(f"unknown OCS_STORE {settings.store!r}")
    store = InMemoryStore(ledger_sink=ledger)
    count = provision_memory_store(store, utc_now(), settings.subscribers_file, settings.seed_subscribers)
    log.info("subscribers provisioned", extra={"ctx": {"count": count, "store": "memory"}})
    return store


class OcsNode:
    """One OCS instance. `store` may be shared between nodes (as a shared database would be)."""

    def __init__(
        self, settings: OcsSettings, *, store: BalanceStore | None = None, plan: TariffPlan | None = None
    ):
        self.settings = settings
        self.plan = plan or TariffPlan.from_toml(settings.tariff_file)
        self.ledger = LedgerWriter(Path(settings.data_dir) / "ledger", settings.node)
        self.store = store if store is not None else build_store(settings, self.ledger)
        self.registry = Registry()
        self.metrics = OcsMetrics(self.registry, node=settings.node, store=self.store.name)
        self.ocs = OnlineChargingSystem(
            self.plan,
            self.store,
            node=settings.node,
            data_dir=settings.data_dir,
            validity_time=settings.validity_time,
            observer=self.metrics,
        )
        self.identity = LocalIdentity(
            origin_host=settings.origin_host,
            origin_realm=settings.origin_realm,
            host_ip=default_host_ip(),
            product_name=f"ocs-sre-platform/{__version__}",
        )
        offload = self.store.name != "memory"
        self.gy = GyApplication(self.ocs, self.identity, metrics=self.metrics, offload=offload)
        self.nchf = NchfApplication(self.ocs, metrics=self.metrics, offload=offload)
        self.peers: set[PeerConnection] = set()
        self.ready = False
        self.accepting = False
        self._servers: list[asyncio.Server] = []
        self._tasks: list[asyncio.Task[None]] = []
        self.metrics.active_sessions.set_function(lambda: self.ocs.active_sessions)
        self.metrics.active_reservations.set_function(self.ocs.active_reservations)
        self.metrics.peers.set_function(lambda: sum(1 for p in self.peers if p.is_open))
        self.metrics.ready.set_function(lambda: 1.0 if self.ready else 0.0)

    @property
    def name(self) -> str:
        return self.settings.node

    @property
    def diameter_port(self) -> int:
        return int(self._servers[0].sockets[0].getsockname()[1]) if self._servers else 0

    def _is_ready(self) -> bool:
        return self.ready and self.store.ping()

    async def start(self) -> None:
        s = self.settings
        host, port = split_hostport(s.diameter_listen, 3868)
        self.accepting = True
        self._servers.append(
            await serve(
                host,
                port,
                self.identity,
                self.gy.handle,
                watchdog_interval=s.watchdog_interval,
                connections=self.peers,
                accept=lambda: self.accepting,
            )
        )
        http = HttpServer()
        self.nchf.register(http)
        admin = HttpServer()
        admin_routes(admin, self.registry.render, self._is_ready)
        self.http_ports: dict[str, int] = {}
        for kind, listen, srv, default in (
            ("nchf", s.http_listen, http, 8080),
            ("admin", s.admin_listen, admin, 9300),
        ):
            if listen:  # empty = disabled; port 0 = ephemeral (tests)
                h, p = split_hostport(listen, default)
                server = await srv.start(h, p)
                self.http_ports[kind] = server.sockets[0].getsockname()[1]
                self._servers.append(server)
        self._tasks.append(asyncio.create_task(self._housekeeping(), name=f"housekeeping-{self.name}"))
        self.ready = True
        log.info(
            "ocs node started",
            extra={
                "ctx": {
                    "event": "node.started",
                    "origin_host": s.origin_host,
                    "diameter": s.diameter_listen,
                    "nchf": s.http_listen,
                    "admin": s.admin_listen,
                    "store": self.store.name,
                }
            },
        )

    async def _housekeeping(self) -> None:
        while True:
            await asyncio.sleep(self.settings.housekeeping_interval)
            try:
                if self.store.name == "memory":
                    self.ocs.housekeeping()
                else:
                    await asyncio.to_thread(self.ocs.housekeeping)
            except Exception:
                log.exception("housekeeping failed")

    async def stop(self, *, drain: bool = True) -> None:
        """Graceful when drain=True; otherwise a crash simulation (connections cut, no DPR)."""
        self.ready = False
        self.accepting = False
        for srv in self._servers:
            srv.close()
        peers = list(self.peers)
        if drain:
            log.info("draining", extra={"ctx": {"event": "shutdown.drain", "peers": len(peers)}})
            await asyncio.gather(
                *(p.drain(self.settings.drain_seconds) for p in peers), return_exceptions=True
            )
            await asyncio.gather(
                *(p.close(c.DisconnectCause.REBOOTING) for p in peers), return_exceptions=True
            )
        else:
            await asyncio.gather(*(p.abort("node crashed") for p in peers), return_exceptions=True)
            lost = self.ocs.sessions.drop_all()  # process memory is gone; reservations stay in the store
            log.warning("node crashed", extra={"ctx": {"event": "node.crashed", "sessions_lost": lost}})
        for task in self._tasks:
            task.cancel()
        for srv in self._servers:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(srv.wait_closed(), 2)
        self._servers.clear()
        self._tasks.clear()
        if drain:
            self.ocs.close()


async def run(settings: OcsSettings) -> None:
    node = OcsNode(settings)
    await node.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await node.stop(drain=True)
    node.ledger.close()


def main() -> None:
    settings = OcsSettings.from_env()
    setup_logging(settings.log_level, settings.node)
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
