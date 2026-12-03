"""Diameter peer connections over TCP with asyncio (RFC 6733 section 5, RFC 3539 watchdog).

One ``PeerConnection`` per TCP connection. It owns framing, the capabilities exchange,
the Device-Watchdog, Disconnect-Peer, request/answer correlation by Hop-by-Hop Identifier
and overload protection (answers ``DIAMETER_TOO_BUSY`` instead of queueing without bound).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum

from ocs.diameter import constants as c
from ocs.diameter.codec import Avp, DiameterDecodeError, Message, avp, peek_length

log = logging.getLogger("ocs.diameter.peer")

RequestHandler = Callable[[Message, "PeerConnection"], Awaitable[Message | None]]
ConnectionCallback = Callable[["PeerConnection"], None]
# Called with (raw message bytes, outbound?) for every message: pcap capture, UI traces.
Tap = Callable[["PeerConnection", bytes, bool], None]


class PeerError(Exception):
    """Capabilities exchange failed or the connection was lost."""


class PeerState(Enum):
    WAIT_CER = "wait-cer"
    WAIT_CEA = "wait-cea"
    OPEN = "open"
    CLOSING = "closing"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class LocalIdentity:
    origin_host: str
    origin_realm: str
    host_ip: str = "127.0.0.1"
    product_name: str = "ocs-sre-platform"
    vendor_id: int = 0
    auth_application_ids: tuple[int, ...] = (c.Application.CREDIT_CONTROL,)
    firmware_revision: int = 1
    origin_state_id: int = field(default_factory=lambda: int(time.time()) & 0xFFFFFFFF)

    def supports(self, app_ids: set[int]) -> bool:
        ours = set(self.auth_application_ids)
        return bool(ours & app_ids) or c.Application.RELAY in app_ids or c.Application.RELAY in ours


def default_host_ip() -> str:
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


class IdGenerator:
    """Hop-by-Hop and End-to-End identifiers as RFC 6733 section 3 recommends.

    End-to-End: high 12 bits from the low bits of the clock, low 20 bits random, then
    monotonically increasing; stays unique across restarts for at least 4 minutes.
    """

    def __init__(self) -> None:
        self._hbh = secrets.randbits(32)
        self._e2e = ((int(time.time()) & 0xFFF) << 20) | secrets.randbits(20)

    def hop_by_hop(self) -> int:
        self._hbh = (self._hbh + 1) & 0xFFFFFFFF
        return self._hbh

    def end_to_end(self) -> int:
        self._e2e = (self._e2e + 1) & 0xFFFFFFFF
        return self._e2e


def make_answer(
    request: Message, identity: LocalIdentity, result_code: int, error_message: str | None = None
) -> Message:
    ans = request.answer()
    if c.is_protocol_error(result_code):
        ans.flags |= c.FLAG_ERROR
    ans.add("Result-Code", result_code)
    ans.add("Origin-Host", identity.origin_host)
    ans.add("Origin-Realm", identity.origin_realm)
    if error_message:
        ans.add("Error-Message", error_message)
    return ans


def _capabilities(msg: Message, identity: LocalIdentity) -> Message:
    msg.add("Origin-Host", identity.origin_host)
    msg.add("Origin-Realm", identity.origin_realm)
    msg.add("Host-IP-Address", identity.host_ip)
    msg.add("Vendor-Id", identity.vendor_id)
    msg.add("Product-Name", identity.product_name)
    msg.add("Origin-State-Id", identity.origin_state_id)
    msg.add("Supported-Vendor-Id", c.VENDOR_3GPP)
    for app_id in identity.auth_application_ids:
        msg.add("Auth-Application-Id", app_id)
    msg.add("Firmware-Revision", identity.firmware_revision)
    return msg


class PeerConnection:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        identity: LocalIdentity,
        *,
        initiator: bool,
        handler: RequestHandler | None = None,
        watchdog_interval: float = 30.0,
        request_timeout: float = 5.0,
        max_inflight: int = 2000,
        on_open: ConnectionCallback | None = None,
        on_close: ConnectionCallback | None = None,
        tap: Tap | None = None,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.identity = identity
        self.initiator = initiator
        self.handler = handler
        self.watchdog_interval = watchdog_interval
        self.request_timeout = request_timeout
        self.max_inflight = max_inflight
        self.on_open = on_open
        self.on_close = on_close
        self.tap = tap

        self.state = PeerState.WAIT_CEA if initiator else PeerState.WAIT_CER
        self.remote_host: str | None = None
        self.remote_realm: str | None = None
        self.remote_applications: set[int] = set()
        self.peername: tuple[str, int] = writer.get_extra_info("peername") or ("?", 0)
        self.close_reason = ""
        self.received_dpr = False

        self.ids = IdGenerator()
        self._pending: dict[int, asyncio.Future[Message]] = {}
        self._inflight: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task[None]] = []
        self._opened = asyncio.Event()
        self._closed = asyncio.Event()
        self._last_rx = time.monotonic()

    # ----------------------------------------------------------------------------- props
    @property
    def is_open(self) -> bool:
        return self.state is PeerState.OPEN

    @property
    def label(self) -> str:
        return self.remote_host or f"{self.peername[0]}:{self.peername[1]}"

    @property
    def inflight(self) -> int:
        return len(self._inflight)

    # ----------------------------------------------------------------------------- life
    async def start(self, cer_timeout: float = 5.0) -> None:
        self._tasks.append(asyncio.create_task(self._read_loop(), name=f"diameter-read-{self.label}"))
        if self.initiator:
            cer = _capabilities(
                Message.request(c.Command.CAPABILITIES_EXCHANGE, proxiable=False), self.identity
            )
            try:
                cea = await self.request(cer, timeout=cer_timeout, allow_before_open=True)
            except (TimeoutError, PeerError) as exc:
                await self.abort(f"no CEA: {exc}")
                raise PeerError(f"capabilities exchange with {self.label} failed: {exc}") from exc
            if cea.result_code != c.ResultCode.SUCCESS:
                await self.abort(f"CEA result {cea.result_code}")
                raise PeerError(f"{self.label} rejected CER with Result-Code {cea.result_code}")
            self._learn_remote(cea)
            self._mark_open()

    async def wait_open(self, timeout: float | None = None) -> None:
        await asyncio.wait_for(self._opened.wait(), timeout)

    async def wait_closed(self) -> None:
        await self._closed.wait()

    async def close(
        self, cause: c.DisconnectCause = c.DisconnectCause.REBOOTING, timeout: float = 2.0
    ) -> None:
        """Graceful close: DPR/DPA, then tear down the transport."""
        if self.state is PeerState.OPEN:
            self.state = PeerState.CLOSING
            dpr = Message.request(c.Command.DISCONNECT_PEER, proxiable=False)
            dpr.add("Origin-Host", self.identity.origin_host)
            dpr.add("Origin-Realm", self.identity.origin_realm)
            dpr.add("Disconnect-Cause", cause)
            with contextlib.suppress(Exception):
                await self.request(dpr, timeout=timeout, allow_before_open=True)
        await self.abort(f"local close ({cause.name})")

    async def drain(self, timeout: float) -> None:
        """Wait for in-flight requests (answers being computed) to complete."""
        if self._inflight:
            await asyncio.wait(set(self._inflight), timeout=timeout)

    async def abort(self, reason: str) -> None:
        if self.state is PeerState.CLOSED:
            return
        was_open = self.state in (PeerState.OPEN, PeerState.CLOSING)
        self.state = PeerState.CLOSED
        self.close_reason = reason
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(PeerError(f"connection to {self.label} closed: {reason}"))
        self._pending.clear()
        current = asyncio.current_task()
        for task in self._tasks:
            if task is not current:
                task.cancel()
        with contextlib.suppress(Exception):
            self.writer.close()
        self._closed.set()
        log.info(
            "peer connection closed",
            extra={"ctx": {"event": "peer.disconnected", "peer": self.label, "reason": reason}},
        )
        if was_open and self.on_close is not None:
            self.on_close(self)

    # ----------------------------------------------------------------------------- send
    async def send(self, msg: Message) -> None:
        data = msg.encode()
        async with self._write_lock:
            if self.state is PeerState.CLOSED:
                raise PeerError(f"connection to {self.label} is closed")
            try:
                self.writer.write(data)
                if self.tap is not None:
                    self.tap(self, data, True)
                await self.writer.drain()
            except (ConnectionError, OSError) as exc:
                # A transport failure is a peer failure for callers: the DRA fails over on
                # PeerError (RFC 6733 5.5.4), it must not see raw socket exceptions.
                raise PeerError(f"connection to {self.label} lost while sending: {exc}") from exc

    async def request(
        self, msg: Message, timeout: float | None = None, *, allow_before_open: bool = False
    ) -> Message:
        if not allow_before_open and self.state is not PeerState.OPEN:
            raise PeerError(f"peer {self.label} is not open ({self.state.value})")
        if not msg.hop_by_hop:
            msg.hop_by_hop = self.ids.hop_by_hop()
        if not msg.end_to_end:
            msg.end_to_end = self.ids.end_to_end()
        fut: asyncio.Future[Message] = asyncio.get_running_loop().create_future()
        self._pending[msg.hop_by_hop] = fut
        try:
            await self.send(msg)
            return await asyncio.wait_for(fut, timeout or self.request_timeout)
        finally:
            self._pending.pop(msg.hop_by_hop, None)

    # ----------------------------------------------------------------------------- receive
    async def _read_loop(self) -> None:
        reason = "remote closed"
        try:
            while True:
                head = await self.reader.readexactly(4)
                length = peek_length(head)
                if length < c.HEADER_LENGTH or length > c.MAX_MESSAGE_LENGTH:
                    reason = f"invalid message length {length}"
                    break
                body = await self.reader.readexactly(length - 4)
                self._last_rx = time.monotonic()
                if self.tap is not None:
                    self.tap(self, head + body, False)
                try:
                    msg = Message.decode(head + body)
                except DiameterDecodeError as exc:
                    reason = f"undecodable message: {exc}"
                    break
                if msg.is_request:
                    await self._on_request(msg)
                else:
                    self._on_answer(msg)
                if self.state is PeerState.CLOSED:
                    return
        except asyncio.IncompleteReadError:
            reason = "remote closed" if not self.received_dpr else "remote disconnected (DPR)"
        except DiameterDecodeError as exc:
            reason = f"framing error: {exc}"
        except (ConnectionError, OSError) as exc:
            reason = f"transport error: {exc}"
        except asyncio.CancelledError:
            return
        await self.abort(reason)

    def _on_answer(self, msg: Message) -> None:
        fut = self._pending.get(msg.hop_by_hop)
        if fut is None or fut.done():
            log.debug("late or unknown answer", extra={"ctx": {"peer": self.label, "hbh": msg.hop_by_hop}})
            return
        fut.set_result(msg)

    async def _on_request(self, msg: Message) -> None:
        cmd = msg.command_code
        if cmd == c.Command.CAPABILITIES_EXCHANGE:
            await self._on_cer(msg)
            return
        if self.state not in (PeerState.OPEN, PeerState.CLOSING):
            # RFC 6733 5.6.4: nothing but CER is acceptable before the connection is open.
            await self.abort(f"{msg.name} received before capabilities exchange")
            return
        if cmd == c.Command.DEVICE_WATCHDOG:
            dwa = make_answer(msg, self.identity, c.ResultCode.SUCCESS)
            await self.send(dwa.add("Origin-State-Id", self.identity.origin_state_id))
            return
        if cmd == c.Command.DISCONNECT_PEER:
            self.received_dpr = True
            await self.send(make_answer(msg, self.identity, c.ResultCode.SUCCESS))
            self.state = PeerState.CLOSING
            return
        if self.handler is None:
            await self.send(make_answer(msg, self.identity, c.ResultCode.COMMAND_UNSUPPORTED))
            return
        if len(self._inflight) >= self.max_inflight:
            await self.send(make_answer(msg, self.identity, c.ResultCode.TOO_BUSY, "overload"))
            return
        task = asyncio.create_task(self._dispatch(msg))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)

    async def _dispatch(self, msg: Message) -> None:
        if self.handler is None:  # installed before the read loop starts
            raise RuntimeError("request received before a handler was installed")
        try:
            answer = await self.handler(msg, self)
        except Exception:
            log.exception("request handler failed", extra={"ctx": {"peer": self.label, "command": msg.name}})
            answer = make_answer(msg, self.identity, c.ResultCode.UNABLE_TO_COMPLY, "internal error")
        if answer is not None:
            with contextlib.suppress(PeerError, ConnectionError):
                await self.send(answer)

    async def _on_cer(self, cer: Message) -> None:
        if self.initiator or self.state is not PeerState.WAIT_CER:
            await self.send(make_answer(cer, self.identity, c.ResultCode.UNABLE_TO_COMPLY, "unexpected CER"))
            return
        self._learn_remote(cer)
        if not self.identity.supports(self.remote_applications):
            await self.send(make_answer(cer, self.identity, c.ResultCode.NO_COMMON_APPLICATION))
            await self.abort("no common application")
            return
        cea = cer.answer()
        cea.add("Result-Code", c.ResultCode.SUCCESS)
        cea.avps.extend(_capabilities(Message(command_code=0), self.identity).avps)
        await self.send(cea)
        self._mark_open()

    def _learn_remote(self, msg: Message) -> None:
        self.remote_host = msg.get("Origin-Host")
        self.remote_realm = msg.get("Origin-Realm")
        apps = {int(a.value) for a in msg.find_all("Auth-Application-Id")}
        apps |= {int(a.value) for a in msg.find_all("Acct-Application-Id")}
        for vsai in msg.find_all("Vendor-Specific-Application-Id"):
            apps |= {int(x.value) for x in vsai.find_all("Auth-Application-Id")}
        self.remote_applications = apps

    def _mark_open(self) -> None:
        self.state = PeerState.OPEN
        self._last_rx = time.monotonic()
        self._opened.set()
        self._tasks.append(asyncio.create_task(self._watchdog(), name=f"diameter-wd-{self.label}"))
        log.info(
            "peer connection open",
            extra={"ctx": {"event": "peer.connected", "peer": self.label, "addr": self.peername[0]}},
        )
        if self.on_open is not None:
            self.on_open(self)

    # ----------------------------------------------------------------------------- watchdog
    async def _watchdog(self) -> None:
        """RFC 3539: send DWR after Tw of silence; no DWA within Tw means the peer is gone."""
        tw = self.watchdog_interval
        jitter = min(2.0, tw * 0.1)
        try:
            while self.state is PeerState.OPEN:
                await asyncio.sleep(tw + random.uniform(-jitter, jitter))
                if time.monotonic() - self._last_rx < tw:
                    continue
                dwr = Message.request(c.Command.DEVICE_WATCHDOG, proxiable=False)
                dwr.add("Origin-Host", self.identity.origin_host)
                dwr.add("Origin-Realm", self.identity.origin_realm)
                dwr.add("Origin-State-Id", self.identity.origin_state_id)
                try:
                    await self.request(dwr, timeout=tw)
                except (TimeoutError, PeerError):
                    await self.abort("watchdog: no DWA within Tw")
                    return
        except asyncio.CancelledError:
            return


# --------------------------------------------------------------------------------------
# Client / server helpers
# --------------------------------------------------------------------------------------
async def connect(
    host: str,
    port: int,
    identity: LocalIdentity,
    *,
    handler: RequestHandler | None = None,
    watchdog_interval: float = 30.0,
    request_timeout: float = 5.0,
    connect_timeout: float = 3.0,
    on_open: ConnectionCallback | None = None,
    on_close: ConnectionCallback | None = None,
    tap: Tap | None = None,
) -> PeerConnection:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), connect_timeout)
    sock = writer.get_extra_info("socket")
    if sock is not None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn = PeerConnection(
        reader,
        writer,
        identity,
        initiator=True,
        handler=handler,
        watchdog_interval=watchdog_interval,
        request_timeout=request_timeout,
        on_open=on_open,
        on_close=on_close,
        tap=tap,
    )
    await conn.start()
    return conn


async def serve(
    host: str,
    port: int,
    identity: LocalIdentity,
    handler: RequestHandler,
    *,
    watchdog_interval: float = 30.0,
    on_open: ConnectionCallback | None = None,
    on_close: ConnectionCallback | None = None,
    connections: set[PeerConnection] | None = None,
    accept: Callable[[], bool] | None = None,
) -> asyncio.Server:
    """Listen for Diameter peers. ``accept`` returning False rejects new TCP connections
    (used while draining on shutdown)."""
    registry = connections if connections is not None else set()

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if accept is not None and not accept():
            writer.close()
            return
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn = PeerConnection(
            reader,
            writer,
            identity,
            initiator=False,
            handler=handler,
            watchdog_interval=watchdog_interval,
            on_open=on_open,
            on_close=on_close,
        )
        registry.add(conn)
        try:
            await conn.start()
            await conn.wait_closed()
        finally:
            registry.discard(conn)

    return await asyncio.start_server(on_client, host, port, reuse_address=True)


def build_ccr_base(
    session_id: str,
    identity: LocalIdentity,
    destination_realm: str,
    request_type: c.CCRequestType,
    request_number: int,
    service_context: str = c.SERVICE_CONTEXT_PS,
    destination_host: str | None = None,
) -> Message:
    """Common part of every CCR; callers append Subscription-Id, MSCC, etc."""
    msg = Message.request(c.Command.CREDIT_CONTROL, c.Application.CREDIT_CONTROL)
    msg.add("Session-Id", session_id)
    msg.add("Origin-Host", identity.origin_host)
    msg.add("Origin-Realm", identity.origin_realm)
    msg.add("Destination-Realm", destination_realm)
    if destination_host:
        msg.add("Destination-Host", destination_host)
    msg.add("Auth-Application-Id", c.Application.CREDIT_CONTROL)
    msg.add("Service-Context-Id", service_context)
    msg.add("CC-Request-Type", request_type)
    msg.add("CC-Request-Number", request_number)
    return msg


def new_session_id(origin_host: str) -> str:
    """RFC 6733 8.8: <DiameterIdentity>;<high 32 bits>;<low 32 bits>[;<optional>]."""
    return f"{origin_host};{int(time.time()) & 0xFFFFFFFF};{secrets.randbits(32)}"


__all__ = [
    "Avp",
    "IdGenerator",
    "LocalIdentity",
    "PeerConnection",
    "PeerError",
    "PeerState",
    "avp",
    "build_ccr_base",
    "connect",
    "default_host_ip",
    "make_answer",
    "new_session_id",
    "serve",
]
