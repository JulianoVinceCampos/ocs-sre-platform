"""Small asyncio HTTP/1.1 server for the admin endpoints and the Nchf API.

Bounded on purpose: header and body size limits, idle timeout on keep-alive connections.
Production 5G SBI uses HTTP/2 over TLS (with OAuth2 from the NRF); see docs/adr/0006.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("ocs.http")

MAX_HEADER = 16 * 1024
MAX_BODY = 1024 * 1024
IDLE_TIMEOUT = 15.0

REASONS = {
    200: "OK",
    201: "Created",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    411: "Length Required",
    413: "Payload Too Large",
    429: "Too Many Requests",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


@dataclass(slots=True)
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    params: dict[str, str] = field(default_factory=dict)
    peer: str = ""  # remote address of the TCP connection (a proxy, when there is one)

    def json(self) -> Any:
        return json.loads(self.body or b"{}")


@dataclass(slots=True)
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, payload: Any, status: int = 200, headers: dict[str, str] | None = None) -> Response:
        return cls(status, json.dumps(payload).encode(), "application/json", headers or {})

    @classmethod
    def problem(cls, status: int, title: str, cause: str, detail: str = "") -> Response:
        """RFC 7807 ProblemDetails, as 3GPP SBI APIs use (TS 29.571)."""
        body = {"title": title, "status": status, "cause": cause}
        if detail:
            body["detail"] = detail
        return cls(status, json.dumps(body).encode(), "application/problem+json")


@dataclass(slots=True)
class StreamResponse(Response):
    """A response written chunk by chunk until the iterator ends or the client goes away
    (Server-Sent Events). It has no Content-Length, so the connection closes at the end."""

    stream: AsyncIterator[bytes] | None = None


Handler = Callable[[Request], Awaitable[Response]]


class HttpServer:
    def __init__(self) -> None:
        self._routes: list[tuple[str, re.Pattern[str], Handler]] = []

    def route(self, method: str, pattern: str, handler: Handler) -> None:
        self._routes.append((method.upper(), re.compile(f"^{pattern}$"), handler))

    async def start(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._client, host, port, limit=MAX_HEADER, reuse_address=True)

    async def dispatch(self, req: Request) -> Response:
        allowed: set[str] = set()
        for method, pattern, handler in self._routes:
            m = pattern.match(req.path)
            if m is None:
                continue
            allowed.add(method)
            # HEAD answers like GET without the body (RFC 9110): uptime monitors and link
            # preview crawlers probe with it.
            if method != req.method and not (req.method == "HEAD" and method == "GET"):
                continue
            req.params = m.groupdict()
            try:
                return await handler(req)
            except json.JSONDecodeError as exc:
                return Response.problem(400, "Malformed JSON", "INVALID_MSG_FORMAT", str(exc))
            except Exception:
                log.exception("http handler failed", extra={"ctx": {"path": req.path}})
                return Response.problem(500, "Internal error", "SYSTEM_FAILURE")
        if not allowed:
            return Response(404, b"")
        if "GET" in allowed:
            allowed.add("HEAD")
        return Response(405, b"", headers={"Allow": ", ".join(sorted(allowed))})

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), IDLE_TIMEOUT)
                except (TimeoutError, asyncio.IncompleteReadError):
                    return
                except asyncio.LimitOverrunError:
                    await self._send(writer, Response(413, b"headers too large"), close=True)
                    return
                lines = head.decode("latin-1").split("\r\n")
                try:
                    method, target, version = lines[0].split(" ", 2)
                except ValueError:
                    await self._send(writer, Response(400, b"bad request line"), close=True)
                    return
                headers: dict[str, str] = {}
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                length = int(headers.get("content-length", "0") or 0)
                if length > MAX_BODY:
                    await self._send(writer, Response(413, b"body too large"), close=True)
                    return
                body = await reader.readexactly(length) if length else b""
                url = urlsplit(target)
                peer = writer.get_extra_info("peername")
                req = Request(method.upper(), url.path, parse_qs(url.query), headers, body)
                req.peer = str(peer[0]) if isinstance(peer, tuple) and peer else ""
                resp = await self.dispatch(req)
                head_only = req.method == "HEAD"
                if isinstance(resp, StreamResponse) and resp.stream is not None:
                    await self._stream(writer, resp, resp.stream, head_only=head_only)
                    return
                close = headers.get("connection", "").lower() == "close" or version == "HTTP/1.0"
                await self._send(writer, resp, close=close, head_only=head_only)
                if close:
                    return
        except (ConnectionError, asyncio.IncompleteReadError):
            return
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    @staticmethod
    async def _send(
        writer: asyncio.StreamWriter, resp: Response, *, close: bool, head_only: bool = False
    ) -> None:
        reason = REASONS.get(resp.status, "Unknown")
        # A HEAD response keeps the Content-Length the GET would have, but sends no body.
        head = [f"HTTP/1.1 {resp.status} {reason}", f"Content-Length: {len(resp.body)}"]
        if resp.body or resp.status not in (204,):
            head.append(f"Content-Type: {resp.content_type}")
        head.extend(f"{k}: {v}" for k, v in resp.headers.items())
        head.append("Connection: close" if close else "Connection: keep-alive")
        body = b"" if head_only else resp.body
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
        await writer.drain()

    @staticmethod
    async def _stream(
        writer: asyncio.StreamWriter,
        resp: Response,
        stream: AsyncIterator[bytes],
        *,
        head_only: bool = False,
    ) -> None:
        reason = REASONS.get(resp.status, "Unknown")
        head = [f"HTTP/1.1 {resp.status} {reason}", f"Content-Type: {resp.content_type}"]
        head.extend(f"{k}: {v}" for k, v in resp.headers.items())
        head.append("Connection: close")
        try:
            writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()
            if head_only:  # never started, so a generator's setup (a viewer joining) never runs
                return
            async for chunk in stream:
                if writer.is_closing():  # the client went away; stop producing
                    break
                writer.write(chunk)
                await writer.drain()
        except OSError:  # ConnectionResetError, BrokenPipeError: the client left mid-stream
            pass
        except Exception:
            log.exception("http stream failed")
        finally:
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()


def admin_routes(
    server: HttpServer,
    render_metrics: Callable[[], str],
    is_ready: Callable[[], bool],
    is_alive: Callable[[], bool] = lambda: True,
) -> None:
    async def metrics(_: Request) -> Response:
        return Response(200, render_metrics().encode(), "text/plain; version=0.0.4; charset=utf-8")

    async def healthz(_: Request) -> Response:
        return Response(200, b"ok\n") if is_alive() else Response(503, b"unhealthy\n")

    async def readyz(_: Request) -> Response:
        return Response(200, b"ready\n") if is_ready() else Response(503, b"not ready\n")

    server.route("GET", "/metrics", metrics)
    server.route("GET", "/healthz", healthz)
    server.route("GET", "/readyz", readyz)
