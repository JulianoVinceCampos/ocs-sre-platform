"""`ocs-demo`: the web console. One container, one port ($PORT), the whole platform behind it.

    docker run -p 8000:8000 ghcr.io/julianovincecampos/ocs-sre-platform ocs-demo
    open http://localhost:8000

Also serves Diameter on 3868 (the DRA) and Prometheus metrics on 9300 (DRA), 9301/9302
(OCS nodes), so external tools - ocs-loadgen, ocs-netprobe, Wireshark, Prometheus - can be
pointed at the running demo.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import os
import re
import signal
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ocs import __version__
from ocs.demo.live import DEMO_PASSWORD, PERSONAS, RateLimiter, clean_cid, operator_handle, sign_in
from ocs.demo.platform import ChallengeBusy, DemoPlatform, DemoSettings
from ocs.observability.http import Handler, HttpServer, Request, Response, StreamResponse
from ocs.observability.logging import JsonFormatter, setup_logging
from ocs.sre import vendor_sla
from ocs.tools import netprobe, oracle_doctor
from ocs.tools.revenue_assurance import reconcile

log = logging.getLogger("ocs.demo")
STATIC = Path(__file__).parent / "static"
# Scripts and styles index.html references; they share one content hash as ?v=.
ASSETS = ("app.css", "app.js", "scene3d.js", "login.js", "guide.js")
mimetypes.add_type("application/manifest+json", ".webmanifest")  # unknown to older Pythons
SAMPLES = Path(__file__).parent / "samples"
MAX_STREAMS = 300  # open live connections; beyond this the console falls back to polling
STREAM_MAX_S = 600  # a stream is closed after 10 min; EventSource reconnects on its own


class RingHandler(logging.Handler):
    """Keeps the last structured log lines for the console's log viewer."""

    def __init__(self, ring: deque[dict[str, Any]]) -> None:
        super().__init__(logging.INFO)
        self.ring = ring
        self.setFormatter(JsonFormatter("demo"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.ring.append(json.loads(self.format(record)))
        except Exception:
            self.handleError(record)


def _q(req: Request, name: str, default: str = "") -> str:
    return (req.query.get(name) or [default])[0]


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _actor(req: Request) -> str:
    """Anonymous nickname of the browser that sent the request (X-Operator-Id)."""
    return operator_handle(clean_cid(req.headers.get("x-operator-id")))


_HOST = re.compile(r"^[A-Za-z0-9.\-]{1,253}(:\d{1,5})?$")


def _origin(req: Request) -> str:
    """scheme://host as the visitor sees it (behind the platform's proxy), for absolute URLs.
    The Host header comes from the client, so anything that is not a plain host name is dropped."""
    host = (req.headers.get("x-forwarded-host") or req.headers.get("host", "")).split(",")[0].strip()
    if not _HOST.match(host):
        return ""
    proto = req.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    if proto not in ("http", "https"):
        proto = "http" if host.startswith(("localhost", "127.0.0.1")) else "https"
    return f"{proto}://{host}"


def _client(req: Request) -> str:
    """Who to rate-limit: the first X-Forwarded-For hop behind a proxy, else the TCP peer."""
    forwarded = req.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or req.peer


def build_api(p: DemoPlatform, logs: deque[dict[str, Any]], examples: Path) -> HttpServer:
    s = HttpServer()

    def route(method: str, pattern: str) -> Callable[[Handler], Handler]:
        def deco(fn: Handler) -> Handler:
            s.route(method, pattern, fn)
            return fn

        return deco

    def bad(msg: str, status: int = 400) -> Response:
        return Response.json({"error": msg}, status)

    # The demo is public and shared: limits per client (and a global ceiling) per minute.
    limits = {
        "chaos": RateLimiter(per_key=20, global_limit=240),
        "challenge": RateLimiter(per_key=4, global_limit=30),
        "load": RateLimiter(per_key=3, global_limit=10),
        "login": RateLimiter(per_key=10, global_limit=300),
        "write": RateLimiter(per_key=120, global_limit=1500),
    }

    def limited(req: Request, bucket: str) -> Response | None:
        if limits[bucket].allow(_client(req)):
            return None
        return Response.json(
            {"error": "muitas ações em pouco tempo; aguarde alguns segundos"}, 429, {"Retry-After": "10"}
        )

    # ----------------------------------------------------------------------- static + probes
    def asset_version() -> str:
        digest = hashlib.sha256()
        for name in ASSETS:
            digest.update((STATIC / name).read_bytes())
        return digest.hexdigest()[:10]

    @route("GET", "/")
    async def index(req: Request) -> Response:
        # Assets are referenced as /static/app.js?v=<content hash>: the page is never cached, the
        # assets are cached for good, and a new image never runs against a stale script.
        version = asset_version()
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ASSETS:
            html = html.replace(f'/static/{name}"', f'/static/{name}?v={version}"')
        # Link previews (LinkedIn, Slack, WhatsApp) need absolute URLs in the Open Graph tags.
        html = html.replace("__ORIGIN__", _origin(req))
        return Response(200, html.encode(), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})

    @route("GET", r"/static/(?P<name>[\w.\-]+)")
    async def static(req: Request) -> Response:
        path = STATIC / req.params["name"]
        if not path.is_file():
            return Response(404, b"not found")
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in (
            "application/javascript",
            "image/svg+xml",
            "application/manifest+json",
        ):
            ctype += "; charset=utf-8"
        cache = "public, max-age=31536000, immutable" if _q(req, "v") else "no-cache"
        return Response(200, path.read_bytes(), ctype, {"Cache-Control": cache})

    @route("GET", "/healthz")
    async def healthz(_: Request) -> Response:
        return Response(200, b"ok\n")

    @route("GET", "/readyz")
    async def readyz(_: Request) -> Response:
        return Response(200, b"ready\n") if p.dra.is_ready() else Response(503, b"no OCS upstream\n")

    # ----------------------------------------------------------------------- dashboard
    @route("GET", "/api/overview")
    async def overview(_: Request) -> Response:
        return Response.json(p.memo("overview", 1.0, p.overview))

    # ----------------------------------------------------------------------- live
    async def frames(cid: str | None) -> AsyncIterator[bytes]:
        key = p.viewers.join(cid)
        try:
            hello = json.dumps({"handle": operator_handle(cid), "version": __version__})
            yield f"retry: 3000\nevent: hello\ndata: {hello}\n\n".encode()
            if p.pulse_frame:
                yield p.pulse_frame
            loop = asyncio.get_running_loop()
            deadline = loop.time() + STREAM_MAX_S
            while loop.time() < deadline:
                yield p.pulse_frame if await p.wait_pulse(15.0) else b": keep-alive\n\n"
        finally:
            p.viewers.leave(key)

    @route("GET", "/api/stream")
    async def stream(req: Request) -> Response:
        """Server-Sent Events: one frame per second with KPIs, business impact, incident,
        challenge, alerts, viewers and the event feed. Computed once, sent to everyone."""
        if p.viewers.connections >= MAX_STREAMS:
            return Response(503, b"too many live connections\n", headers={"Retry-After": "30"})
        return StreamResponse(
            200,
            b"",
            "text/event-stream; charset=utf-8",
            {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
            stream=frames(clean_cid(_q(req, "cid"))),
        )

    @route("GET", "/api/pulse")
    async def pulse(_: Request) -> Response:
        return Response.json(p.pulse)

    # ----------------------------------------------------------------------- demo sign-in
    @route("GET", "/api/users")
    async def users(_: Request) -> Response:
        return Response.json({"users": [u.view() for u in PERSONAS], "password": DEMO_PASSWORD})

    @route("POST", "/api/login")
    async def login(req: Request) -> Response:
        if (deny := limited(req, "login")) is not None:
            return deny
        body = req.json()
        if not isinstance(body, dict):
            return bad("envie user e password")
        persona = sign_in(str(body.get("user", "")), str(body.get("password", "")))
        if persona is None:
            return Response.json({"error": "usuário ou senha inválidos"}, 401)
        handle = _actor(req)
        p.event("login", f"{handle} entrou no plantão como {persona.role}", handle)
        return Response.json({**persona.view(), "handle": handle})

    @route("GET", "/api/whoami")
    async def whoami(req: Request) -> Response:
        return Response.json({"handle": operator_handle(clean_cid(_q(req, "cid")))})

    @route("GET", "/api/incidents")
    async def incidents(_: Request) -> Response:
        return Response.json(p.incidents_view())

    @route("GET", "/api/challenge")
    async def challenge(_: Request) -> Response:
        return Response.json(p.challenge_view())

    @route("POST", "/api/challenge")
    async def challenge_start(req: Request) -> Response:
        if (deny := limited(req, "challenge")) is not None:
            return deny
        try:
            return Response.json(p.start_challenge(_actor(req)))
        except ChallengeBusy as exc:
            return bad(str(exc), 409)

    @route("GET", "/api/series")
    async def series(req: Request) -> Response:
        return Response.json(p.series(_int(_q(req, "seconds", "120"), 120)))

    @route("GET", "/api/info")
    async def info(_: Request) -> Response:
        st = p.settings
        return Response.json(
            {
                "version": __version__,
                "repo_url": st.repo_url,
                "diameter": st.dra_listen,
                "admin_ports": {
                    "ocs-a": st.admin_ports[0],
                    "ocs-b": st.admin_ports[1],
                    "dra": st.admin_ports[2],
                }
                if st.admin_ports
                else None,
                "synthetic_subscribers": st.synthetic,
                "validity_time": st.validity_time,
                "uptime_s": round(time.time() - p.started_at),
            }
        )

    # ----------------------------------------------------------------------- subscribers
    @route("GET", "/api/subscribers")
    async def subscribers(req: Request) -> Response:
        return Response.json(p.subscribers(_q(req, "q").strip(), _int(_q(req, "limit", "30"), 30)))

    @route("GET", r"/api/subscribers/(?P<id>\d{5,20})")
    async def subscriber(req: Request) -> Response:
        detail = p.subscriber(req.params["id"])
        return Response.json(detail) if detail else bad("assinante não encontrado", 404)

    @route("POST", r"/api/subscribers/(?P<id>\d{5,20})/topup")
    async def topup(req: Request) -> Response:
        if (deny := limited(req, "write")) is not None:
            return deny
        try:
            return Response.json(p.topup(req.params["id"], float(req.json().get("amount", 0))))
        except (ValueError, KeyError) as exc:
            return bad(str(exc))

    @route("POST", r"/api/subscribers/(?P<id>\d{5,20})/status")
    async def status(req: Request) -> Response:
        if (deny := limited(req, "write")) is not None:
            return deny
        try:
            return Response.json(p.set_status(req.params["id"], str(req.json().get("status", ""))))
        except (ValueError, KeyError) as exc:
            return bad(str(exc))

    @route("GET", "/api/catalog")
    async def catalog(_: Request) -> Response:
        return Response.json(p.catalog())

    @route("GET", "/api/cdrs")
    async def cdrs(req: Request) -> Response:
        return Response.json(p.cdrs(_int(_q(req, "limit", "50"), 50)))

    # ----------------------------------------------------------------------- simulator
    @route("POST", "/api/sim/session")
    async def sim_open(req: Request) -> Response:
        if (deny := limited(req, "write")) is not None:
            return deny
        b = req.json()
        try:
            return Response.json(
                await p.sim_open(
                    str(b.get("msisdn", "")),
                    str(b.get("service", "data")),
                    str(b.get("location", "home")),
                    str(b.get("when", "now")),
                )
            )
        except ValueError as exc:
            return bad(str(exc))

    @route("POST", "/api/sim/update")
    async def sim_update(req: Request) -> Response:
        if (deny := limited(req, "write")) is not None:
            return deny
        b = req.json()
        used = b.get("used")
        try:
            return Response.json(
                await p.sim_update(
                    str(b.get("session_id", "")),
                    None if used is None else int(used),
                    bool(b.get("terminate")),
                )
            )
        except KeyError:
            return bad("sessão não encontrada ou encerrada", 404)

    @route("GET", "/api/sim/sessions")
    async def sim_list(_: Request) -> Response:
        return Response.json([x.to_dict() for x in p.sim_sessions.values() if not x.closed])

    @route("POST", "/api/sim/event")
    async def sim_event(req: Request) -> Response:
        if (deny := limited(req, "write")) is not None:
            return deny
        b = req.json()
        try:
            return Response.json(
                await p.sim_event(
                    str(b.get("msisdn", "")), str(b.get("action", "sms")), str(b.get("location", "home"))
                )
            )
        except ValueError as exc:
            return bad(str(exc))

    @route("POST", "/api/sim/nchf")
    async def sim_nchf(req: Request) -> Response:
        if (deny := limited(req, "write")) is not None:
            return deny
        b = req.json()
        op = str(b.get("operation", "create"))
        if op not in ("create", "update", "release") or (op != "create" and not b.get("ref")):
            return bad("operação inválida")
        try:
            return Response.json(
                await p.sim_nchf(
                    str(b.get("msisdn", "")),
                    op,
                    b.get("ref"),
                    max(0, _int(b.get("used"), 0)),
                    _int(b.get("seq"), 0),
                )
            )
        except KeyError:
            return bad("assinante não encontrado", 404)
        except RuntimeError as exc:
            return bad(str(exc), 503)

    # ----------------------------------------------------------------------- load + chaos + SLO
    @route("POST", "/api/load")
    async def load_start(req: Request) -> Response:
        if (deny := limited(req, "load")) is not None:
            return deny
        b = req.json()
        try:
            return Response.json(
                p.start_load(
                    _int(b.get("sessions"), 500),
                    _int(b.get("concurrency"), 20),
                    float(b.get("roaming", 0.1)),
                    float(b.get("sms", 0.2)),
                    _actor(req),
                )
            )
        except RuntimeError as exc:
            return bad(str(exc), 409)

    @route("GET", "/api/load")
    async def load_state(_: Request) -> Response:
        return Response.json(p.load_state)

    @route("GET", "/api/load/pcap")
    async def load_pcap(_: Request) -> Response:
        if not p.pcap_path.exists() or p.load_state.get("status") == "running":
            return bad("nenhuma captura disponível", 404)
        return Response(
            200,
            p.pcap_path.read_bytes(),
            "application/vnd.tcpdump.pcap",
            {"Content-Disposition": 'attachment; filename="ocs-gy-loadtest.pcap"'},
        )

    @route("POST", "/api/chaos")
    async def chaos(req: Request) -> Response:
        if (deny := limited(req, "chaos")) is not None:
            return deny
        b = req.json()
        try:
            value = b.get("value")
            return Response.json(
                await p.chaos(
                    str(b.get("target", "")),
                    str(b.get("action", "")),
                    None if value is None else float(value),
                    _actor(req),
                )
            )
        except KeyError:
            return bad("nó desconhecido", 404)
        except ChallengeBusy as exc:
            return bad(str(exc), 409)
        except ValueError as exc:
            return bad(str(exc))

    @route("POST", "/api/traffic")
    async def traffic(req: Request) -> Response:
        if (deny := limited(req, "chaos")) is not None:
            return deny
        try:
            return Response.json({"traffic_sps": p.set_traffic(float(req.json().get("sps", 3)), _actor(req))})
        except ChallengeBusy as exc:
            return bad(str(exc), 409)

    @route("GET", "/api/slo")
    async def slo(_: Request) -> Response:
        return Response.json(p.memo("slo", 1.0, p.slo))

    @route("POST", "/api/slo/calc")
    async def slo_calc(req: Request) -> Response:
        b = req.json()
        try:
            elapsed = b.get("elapsed_days")
            return Response.json(
                p.budget_calc(
                    float(b["objective"]),
                    float(b["good"]),
                    float(b["total"]),
                    float(b.get("window_days", 30)),
                    float(elapsed) if elapsed else None,
                )
            )
        except (KeyError, ValueError) as exc:
            return bad(f"parâmetros inválidos: {exc}")

    # ----------------------------------------------------------------------- tools
    @route("GET", "/api/ra")
    async def ra(_: Request) -> Response:
        result = await asyncio.to_thread(reconcile, p.data / "cdr", p.data / "ledger")
        return Response.json(result)

    @route("GET", "/api/vendor-sla")
    async def vendor(req: Request) -> Response:
        folder = examples / "vendor-sla"
        period = _q(req, "period", "2026-11")
        csv_path = folder / f"incidents-{period}.csv"
        if not csv_path.exists():
            return bad(f"sem incidentes para {period}", 404)
        contract = vendor_sla.Contract.load(folder / "contract.toml")
        result = vendor_sla.settle(contract, vendor_sla.load_incidents(csv_path), period)
        return Response.json({**result, "markdown": vendor_sla.render_markdown(result)})

    @route("GET", "/api/oracle-doctor")
    async def doctor(_: Request) -> Response:
        snapshot = json.loads((SAMPLES / "oracle_snapshot.json").read_text(encoding="utf-8"))
        now = datetime.fromisoformat(snapshot["captured_at"])
        results = snapshot["results"]
        for row in results.get("stale_reservations", []):
            if isinstance(row.get("OLDEST_EXPIRES_AT"), str):
                row["OLDEST_EXPIRES_AT"] = datetime.fromisoformat(row["OLDEST_EXPIRES_AT"])
        findings = oracle_doctor.diagnose(results, now)
        return Response.json(
            {
                "source": snapshot["description"],
                "captured_at": snapshot["captured_at"],
                "findings": [f.__dict__ for f in findings],
                "markdown": oracle_doctor.render_markdown(results, {}, findings, now),
            }
        )

    @route("GET", "/api/netprobe")
    async def probe(req: Request) -> Response:
        targets = {
            "dra": p.dra_target,
            "ocs-a": p.settings.node_listen[0],
            "ocs-b": p.settings.node_listen[1],
            "closed": "127.0.0.1:1",
            "dns": "ocs-inexistente.invalid:3868",
            "filtered": "10.255.255.1:3868",
        }
        key = _q(req, "target", "dra")
        if key not in targets:
            return bad("alvo inválido")
        result = await netprobe.probe(
            targets[key],
            count=_int(_q(req, "count", "5"), 5),
            timeout=1.5,
            interval=0.05,
            origin_host="netprobe-console.ocs.lab",
        )
        return Response.json({**result.to_dict(), "text": netprobe.render(result)})

    @route("GET", r"/api/metrics/(?P<target>ocs-a|ocs-b|dra)")
    async def metrics(req: Request) -> Response:
        t = req.params["target"]
        registry = p.dra.registry if t == "dra" else p.nodes[t].registry
        return Response(200, registry.render().encode(), "text/plain; version=0.0.4; charset=utf-8")

    @route("GET", "/api/logs")
    async def get_logs(req: Request) -> Response:
        limit = max(1, min(_int(_q(req, "limit", "100"), 100), 500))
        return Response.json(list(logs)[-limit:][::-1])

    return s


async def serve(settings: DemoSettings) -> None:
    logs: deque[dict[str, Any]] = deque(maxlen=500)
    logging.getLogger().addHandler(RingHandler(logs))
    platform = DemoPlatform(settings)
    await platform.start()
    examples = Path(os.environ.get("OCS_DEMO_EXAMPLES", "examples"))
    api = build_api(platform, logs, examples)
    server = await api.start(settings.host, settings.port)
    log.info(
        "console listening",
        extra={"ctx": {"event": "demo.started", "port": settings.port, "diameter": settings.dra_listen}},
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    server.close()
    await platform.stop()


def main() -> None:
    setup_logging(os.environ.get("OCS_LOG_LEVEL", "INFO"), "demo")
    settings = DemoSettings.from_env()
    print(
        f"ocs-demo {__version__}: console on http://{settings.host}:{settings.port}  Diameter (DRA) "
        f"{settings.dra_listen}",
        flush=True,
    )
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
