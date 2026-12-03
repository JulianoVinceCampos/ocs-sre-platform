"""`ocs-dra`: Diameter Routing Agent in proxy mode in front of the OCS pool.

* Clients (PGW/PCEF, IMS AS, SMSC) keep one long-lived connection to the DRA instead of a
  full mesh to every OCS node.
* Upstreams come from a static list and/or a DNS name re-resolved periodically (Kubernetes
  headless Service: only Ready pods are published). DNS failures keep the last good set.
* Each upstream connection is supervised: CER/CEA, Device-Watchdog, reconnect with jittered
  exponential backoff, longer pause after the peer sent DPR.
* Routing: Destination-Host when present and open; when it names a known peer that is down
  the answer is 3002 (the session state lives there). Otherwise rendezvous hashing on the
  subscriber (fallback Session-Id).
* Failover: if the chosen connection dies with the request in flight, the request is resent
  once to the next candidate with the T flag (only when not pinned by Destination-Host).
  Timeouts are not retried: the first node may have charged already.
* Loop detection via Route-Record (3005); the DRA appends its own Route-Record.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import signal
import socket
import time
from dataclasses import dataclass, field

from ocs import __version__
from ocs.diameter import constants as c
from ocs.diameter.codec import Message, avp
from ocs.diameter.peer import (
    LocalIdentity,
    PeerConnection,
    PeerError,
    Tap,
    connect,
    default_host_ip,
    make_answer,
    serve,
)
from ocs.dra.routing import has_loop, hrw_rank, routing_key
from ocs.observability.http import HttpServer, admin_routes
from ocs.observability.logging import setup_logging
from ocs.observability.metrics import Registry
from ocs.server import split_hostport

log = logging.getLogger("ocs.dra")


@dataclass
class DraSettings:
    origin_host: str = ""
    origin_realm: str = "ocs.lab"
    listen: str = "0.0.0.0:3868"
    admin_listen: str = "0.0.0.0:9300"
    upstreams: list[str] = field(default_factory=list)
    upstream_dns: str = ""
    discovery_interval: float = 10.0
    request_timeout: float = 2.0
    watchdog_interval: float = 6.0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.origin_host:
            self.origin_host = f"{socket.gethostname().split('.')[0]}.{self.origin_realm}"

    @classmethod
    def from_env(cls) -> DraSettings:
        env = os.environ.get
        return cls(
            origin_host=env("DRA_ORIGIN_HOST", ""),
            origin_realm=env("DRA_ORIGIN_REALM", "ocs.lab"),
            listen=env("DRA_LISTEN", "0.0.0.0:3868"),
            admin_listen=env("DRA_ADMIN_LISTEN", "0.0.0.0:9300"),
            upstreams=[u.strip() for u in env("DRA_UPSTREAMS", "").split(",") if u.strip()],
            upstream_dns=env("DRA_UPSTREAM_DNS", ""),
            discovery_interval=float(env("DRA_DISCOVERY_INTERVAL", "10")),
            request_timeout=float(env("DRA_REQUEST_TIMEOUT", "2.0")),
            watchdog_interval=float(env("DRA_WATCHDOG_INTERVAL", "6")),
            log_level=env("DRA_LOG_LEVEL", env("OCS_LOG_LEVEL", "INFO")),
        )


@dataclass
class Upstream:
    host: str
    port: int
    wanted: bool = True
    conn: PeerConnection | None = None
    identity: str | None = None
    last_error: str = ""
    connected_since: float | None = None
    task: asyncio.Task[None] | None = None

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def name(self) -> str:
        return self.identity or self.address

    @property
    def is_open(self) -> bool:
        return self.conn is not None and self.conn.is_open


class Dra:
    def __init__(self, settings: DraSettings, *, tap: Tap | None = None) -> None:
        self.settings = settings
        self.tap = tap
        self.identity = LocalIdentity(
            origin_host=settings.origin_host,
            origin_realm=settings.origin_realm,
            host_ip=default_host_ip(),
            product_name=f"ocs-sre-platform-dra/{__version__}",
        )
        self.upstreams: dict[str, Upstream] = {}
        self.clients: set[PeerConnection] = set()
        self.registry = Registry()
        r = self.registry
        self.m_requests = r.counter(
            "dra_requests_total", "Requests handled by the DRA", ["upstream", "result"]
        )
        self.m_duration = r.histogram("dra_request_duration_seconds", "Request time through the DRA")
        self.m_up = r.gauge("dra_upstream_up", "1 if the upstream OCS connection is open", ["upstream"])
        self.m_failovers = r.counter(
            "dra_failovers_total", "Requests resent to another OCS after a connection loss"
        )
        self.m_clients = r.gauge("dra_client_connections", "Open client (PCEF/SMF/SMSC) connections")
        self.m_clients.set_function(lambda: sum(1 for cl in self.clients if cl.is_open))
        self._servers: list[asyncio.Server] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._dns_targets: set[tuple[str, int]] = set()

    # ------------------------------------------------------------------------- lifecycle
    @property
    def port(self) -> int:
        return int(self._servers[0].sockets[0].getsockname()[1]) if self._servers else 0

    def is_ready(self) -> bool:
        return any(up.is_open for up in self.upstreams.values())

    async def start(self) -> None:
        s = self.settings
        host, port = split_hostport(s.listen, 3868)
        self._servers.append(
            await serve(
                host, port, self.identity, self.route, watchdog_interval=30.0, connections=self.clients
            )
        )
        if s.admin_listen:
            h, p = split_hostport(s.admin_listen, 9300)
            admin = HttpServer()
            admin_routes(admin, self.registry.render, self.is_ready)
            self._servers.append(await admin.start(h, p))
        await self._reconcile()
        self._tasks.append(asyncio.create_task(self._discovery_loop(), name="dra-discovery"))
        log.info(
            "dra started",
            extra={
                "ctx": {
                    "event": "dra.started",
                    "listen": s.listen,
                    "upstreams": s.upstreams,
                    "dns": s.upstream_dns,
                }
            },
        )

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for up in self.upstreams.values():
            up.wanted = False
            if up.task:
                up.task.cancel()
            if up.conn:
                await up.conn.close(c.DisconnectCause.REBOOTING)
        for cl in list(self.clients):
            await cl.close(c.DisconnectCause.REBOOTING)
        for srv in self._servers:
            srv.close()

    # ------------------------------------------------------------------------- discovery
    async def _targets(self) -> set[tuple[str, int]]:
        targets = {split_hostport(u, 3868) for u in self.settings.upstreams}
        if self.settings.upstream_dns:
            host, port = split_hostport(self.settings.upstream_dns, 3868)
            try:
                infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
                self._dns_targets = {(str(info[4][0]), port) for info in infos}
            except OSError as exc:
                # Serve stale: a DNS hiccup must not tear down healthy Diameter connections.
                log.warning(
                    "dns discovery failed; keeping last known upstreams", extra={"ctx": {"error": str(exc)}}
                )
            targets |= self._dns_targets
        return targets

    async def _reconcile(self) -> None:
        targets = await self._targets()
        for host, port in targets:
            key = f"{host}:{port}"
            if key not in self.upstreams:
                up = Upstream(host, port)
                self.upstreams[key] = up
                up.task = asyncio.create_task(self._maintain(up), name=f"dra-upstream-{key}")
        for key, up in list(self.upstreams.items()):
            if (up.host, up.port) not in targets:
                up.wanted = False
                if up.conn is not None:
                    await up.conn.close(c.DisconnectCause.REBOOTING)
                if up.task:
                    up.task.cancel()
                self.m_up.remove(upstream=up.name)
                del self.upstreams[key]

    async def _discovery_loop(self) -> None:
        while True:
            await asyncio.sleep(self.settings.discovery_interval)
            with contextlib.suppress(Exception):
                await self._reconcile()

    async def _maintain(self, up: Upstream) -> None:
        backoff = 0.5
        while up.wanted:
            try:
                conn = await connect(
                    up.host,
                    up.port,
                    self.identity,
                    watchdog_interval=self.settings.watchdog_interval,
                    request_timeout=self.settings.request_timeout,
                    connect_timeout=2.0,
                    tap=self.tap,
                )
                up.conn, up.identity, up.connected_since, up.last_error = (
                    conn,
                    conn.remote_host,
                    time.time(),
                    "",
                )
                self.m_up.set(1, upstream=up.name)
                backoff = 0.5
                await conn.wait_closed()
                up.last_error = conn.close_reason
                if conn.received_dpr:
                    backoff = 2.0
            except asyncio.CancelledError:
                return
            except (OSError, TimeoutError, PeerError) as exc:
                up.last_error = str(exc) or exc.__class__.__name__
            up.conn, up.connected_since = None, None
            self.m_up.set(0, upstream=up.name)
            await asyncio.sleep(backoff * random.uniform(0.8, 1.2))
            backoff = min(backoff * 2, 10.0)

    # ------------------------------------------------------------------------- routing
    def _error(self, msg: Message, code: int, text: str, result: str, upstream: str = "none") -> Message:
        self.m_requests.inc(upstream=upstream, result=result)
        return make_answer(msg, self.identity, code, text)

    async def route(self, msg: Message, client: PeerConnection) -> Message:
        started = time.perf_counter()
        try:
            return await self._route(msg)
        finally:
            self.m_duration.observe(time.perf_counter() - started)

    async def _route(self, msg: Message) -> Message:
        if has_loop(msg, self.identity.origin_host):
            return self._error(msg, c.ResultCode.LOOP_DETECTED, "routing loop", "loop")
        open_peers = {
            up.identity: up.conn for up in self.upstreams.values() if up.is_open and up.identity and up.conn
        }
        known = {up.identity for up in self.upstreams.values() if up.identity}
        dest = msg.get("Destination-Host")
        pinned = bool(dest and dest in open_peers)
        if pinned:
            candidates = [str(dest)]
        elif dest and dest in known:
            return self._error(
                msg, c.ResultCode.UNABLE_TO_DELIVER, f"{dest} unavailable", "no_upstream", str(dest)
            )
        else:
            candidates = hrw_rank(routing_key(msg), list(open_peers))
        if not candidates:
            return self._error(msg, c.ResultCode.UNABLE_TO_DELIVER, "no OCS available", "no_upstream")

        last_error = ""
        for attempt, name in enumerate(candidates[:2]):
            conn = open_peers[name]
            flags = msg.flags | (c.FLAG_RETRANSMIT if attempt else 0)
            fwd = Message(
                command_code=msg.command_code,
                application_id=msg.application_id,
                flags=flags,
                hop_by_hop=0,  # the upstream connection assigns its own Hop-by-Hop id
                end_to_end=msg.end_to_end,  # End-to-End is preserved end to end
                avps=[*msg.avps, avp("Route-Record", self.identity.origin_host)],
            )
            try:
                answer = await conn.request(fwd, timeout=self.settings.request_timeout)
            except TimeoutError:
                return self._error(msg, c.ResultCode.UNABLE_TO_DELIVER, f"{name} timeout", "timeout", name)
            except PeerError as exc:
                last_error = str(exc)
                if pinned or attempt == 1 or len(candidates) == 1:
                    break
                self.m_failovers.inc()
                log.warning(
                    "failover to next OCS",
                    extra={
                        "ctx": {
                            "event": "dra.failover",
                            "from": name,
                            "to": candidates[1],
                            "session_id": msg.session_id,
                        }
                    },
                )
                continue
            answer.hop_by_hop = msg.hop_by_hop
            self.m_requests.inc(upstream=name, result="routed")
            return answer
        return self._error(msg, c.ResultCode.UNABLE_TO_DELIVER, f"upstream lost: {last_error}", "error")

    def snapshot(self) -> list[dict[str, object]]:
        return [
            {
                "name": up.name,
                "address": up.address,
                "up": up.is_open,
                "inflight": up.conn.inflight if up.conn else 0,
                "since": up.connected_since,
                "last_error": up.last_error,
            }
            for up in sorted(self.upstreams.values(), key=lambda u: u.name)
        ]


async def run(settings: DraSettings) -> None:
    dra = Dra(settings)
    await dra.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await dra.stop()


def main() -> None:
    settings = DraSettings.from_env()
    setup_logging(settings.log_level, settings.origin_host.split(".")[0])
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
