"""The single-process demo behind the web console: simulator, chaos, SLO and the HTTP API."""

import asyncio
import json
import socket
import tempfile
import unittest
from collections import deque
from pathlib import Path

from ocs.demo.app import build_api
from ocs.demo.platform import DemoPlatform, DemoSettings, EdgeRecorder, _writable_dir, is_bad
from ocs.observability.http import Request
from tests.helpers import CONFIG

ROOT = Path(__file__).resolve().parents[1]
RICH, BROKE = "5511990000001", "5511990000004"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class RecorderTests(unittest.TestCase):
    def test_sli_classification(self) -> None:
        self.assertFalse(is_bad(2001))
        self.assertFalse(is_bad(4012))  # credit limit reached is a correct answer
        for rc in (None, 3002, 5012, 5031):
            self.assertTrue(is_bad(rc), rc)

    def test_window_and_series(self) -> None:
        now = [1000.0]
        rec = EdgeRecorder(clock=lambda: now[0])
        for i in range(100):
            rec.record(2001 if i % 10 else 5012, 80.0 if i < 5 else 2.0, "ocs-a")
        now[0] += 1
        rec.record(2001, 1.0, "ocs-b")
        w = rec.window(10)
        self.assertEqual((w["count"], w["bad"], w["slow"]), (101, 10, 5))
        self.assertEqual(w["by_node"], {"ocs-a": 100, "ocs-b": 1})
        series = rec.series(3)  # second 1001 is still being counted: not plotted yet
        self.assertEqual([(p["t"], p["tps"]) for p in series], [(998, 0), (999, 0), (1000, 100)])


class DataDirTests(unittest.TestCase):
    def test_falls_back_to_temp_dir_when_not_writable(self) -> None:
        # Hugging Face runs the image as UID 1000 and cannot write to /app/var (UID 10001).
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "file"
            blocker.write_text("x")
            chosen = _writable_dir(blocker / "sub")  # parent is a file, so mkdir fails
        self.assertEqual(chosen, Path(tempfile.gettempdir()) / "ocs-demo")


class DemoPlatformTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        settings = DemoSettings(
            host="127.0.0.1",
            port=0,
            data_dir=self.tmp.name,
            dra_listen="127.0.0.1:0",
            node_listen=(f"127.0.0.1:{free_port()}", f"127.0.0.1:{free_port()}"),
            nchf_listen="127.0.0.1:0",
            admin_ports=None,
            tariff_file=str(CONFIG / "tariffs.toml"),
            subscribers_file=str(CONFIG / "subscribers.toml"),
            synthetic=30,
            traffic_sps=25,
            think_time=0.05,
        )
        self.p = DemoPlatform(settings)
        await self.p.start()
        self.api = build_api(self.p, deque(maxlen=10), ROOT / "examples")

    async def asyncTearDown(self) -> None:
        await self.p.stop()
        self.tmp.cleanup()

    async def call(
        self, method: str, path: str, body: dict | None = None, query: str = ""
    ) -> tuple[int, object]:
        from urllib.parse import parse_qs

        req = Request(method, path, parse_qs(query), {}, json.dumps(body or {}).encode())
        resp = await self.api.dispatch(req)
        payload = json.loads(resp.body) if resp.content_type.startswith("application/json") else resp.body
        return resp.status, payload

    async def wait_for(self, predicate, timeout: float = 8.0) -> None:  # type: ignore[no-untyped-def]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not predicate():
            if loop.time() > deadline:
                self.fail("condition not reached")
            await asyncio.sleep(0.05)

    async def test_interactive_data_session_end_to_end(self) -> None:
        before = self.p.subscriber(RICH)
        assert before is not None
        status, opened = await self.call(
            "POST", "/api/sim/session", {"msisdn": RICH, "service": "data", "location": "home", "when": "now"}
        )
        self.assertEqual(status, 200)
        step = opened["step"]  # type: ignore[index]
        self.assertEqual((step["result_code"], step["mscc_result_code"]), (2001, 2001))
        self.assertEqual(step["granted"], 10 * 1024 * 1024)
        self.assertEqual(step["path"][1], "dra-1.ocs.lab")
        self.assertEqual(step["request"]["name"], "CCR")
        sid = opened["session"]["id"]  # type: ignore[index]

        _, upd = await self.call("POST", "/api/sim/update", {"session_id": sid, "used": 4_000_000})
        self.assertEqual(upd["step"]["result_code"], 2001)  # type: ignore[index]
        _, term = await self.call(
            "POST", "/api/sim/update", {"session_id": sid, "used": 1_000, "terminate": True}
        )
        self.assertTrue(term["session"]["closed"])  # type: ignore[index]

        after = self.p.subscriber(RICH)
        assert after is not None
        data = next(b for b in after["buckets"] if b["id"] == "data-30d")
        self.assertEqual(data["reserved"], 0)
        self.assertEqual(data["amount"], 1073741824 - 4_001_000)  # allowances are consumed byte-exact
        self.assertTrue(any(c["session_id"] == sid for c in after["cdrs"]))

    async def test_business_outcomes_and_events(self) -> None:
        _, broke = await self.call("POST", "/api/sim/session", {"msisdn": BROKE, "service": "data"})
        self.assertEqual(broke["step"]["mscc_result_code"], 4012)  # type: ignore[index]
        self.assertTrue(broke["session"]["closed"])  # type: ignore[index]
        _, sms = await self.call("POST", "/api/sim/event", {"msisdn": RICH, "action": "sms"})
        self.assertEqual(sms["result_code"], 2001)  # type: ignore[index]
        _, price = await self.call(
            "POST", "/api/sim/event", {"msisdn": RICH, "action": "price", "location": "world"}
        )
        self.assertAlmostEqual(price["cost_brl"], 1.49)  # type: ignore[index]
        status, top = await self.call("POST", f"/api/subscribers/{BROKE}/topup", {"amount": 10})
        self.assertEqual((status, top["main_balance_brl"]), (200, 10.0))  # type: ignore[index]
        await self.call("POST", f"/api/subscribers/{BROKE}/status", {"status": "SUSPENDED"})
        _, denied = await self.call("POST", "/api/sim/session", {"msisdn": BROKE, "service": "data"})
        self.assertEqual(denied["step"]["result_code"], 4010)  # type: ignore[index]

    async def test_nchf_flow(self) -> None:
        _, created = await self.call(
            "POST", "/api/sim/nchf", {"msisdn": RICH, "operation": "create", "seq": 0}
        )
        self.assertEqual(created["status"], 201)  # type: ignore[index]
        ref = created["ref"]  # type: ignore[index]
        _, upd = await self.call(
            "POST",
            "/api/sim/nchf",
            {"msisdn": RICH, "operation": "update", "ref": ref, "used": 2_000_000, "seq": 1},
        )
        self.assertEqual(upd["status"], 200)  # type: ignore[index]
        _, rel = await self.call(
            "POST",
            "/api/sim/nchf",
            {"msisdn": RICH, "operation": "release", "ref": ref, "used": 100, "seq": 2},
        )
        self.assertEqual(rel["status"], 204)  # type: ignore[index]

    async def test_background_traffic_chaos_and_slo(self) -> None:
        await self.wait_for(lambda: self.p.recorder.totals["count"] > 20)
        _, ov = await self.call("GET", "/api/overview")
        self.assertTrue(all(n["up"] for n in ov["nodes"]))  # type: ignore[index]
        self.assertGreater(ov["kpi"]["tps"], 0)  # type: ignore[index]

        await self.call("POST", "/api/chaos", {"target": "ocs-b", "action": "crash"})
        _, slo = await self.call("GET", "/api/slo")
        self.assertIn("OCSNotReady", {a["alert"] for a in slo["firing"]})  # type: ignore[index]
        await self.call("POST", "/api/chaos", {"target": "ocs-b", "action": "start"})
        await self.wait_for(lambda: all(u["up"] for u in self.p.dra.snapshot()), timeout=10)

        await self.call("POST", "/api/chaos", {"target": "ocs-a", "action": "errors", "value": 100})
        await self.call("POST", "/api/chaos", {"target": "ocs-b", "action": "errors", "value": 100})
        await asyncio.sleep(1.5)
        _, slo = await self.call("GET", "/api/slo")
        self.assertIn("OCSAvailabilityBudgetBurnFast", {a["alert"] for a in slo["firing"]})  # type: ignore[index]
        for node in ("ocs-a", "ocs-b"):
            await self.call("POST", "/api/chaos", {"target": node, "action": "heal"})

    async def test_autoheal_after_visitors_leave_it_broken(self) -> None:
        await self.call("POST", "/api/chaos", {"target": "ocs-a", "action": "crash"})
        await self.call("POST", "/api/chaos", {"target": "ocs-b", "action": "latency", "value": 80})
        self.p.settings.autoheal_s = 60
        await self.p._autoheal()
        self.assertFalse(self.p.nodes["ocs-a"].ready)  # the last chaos action was just now
        self.p.last_chaos -= 61
        await self.p._autoheal()
        self.assertTrue(self.p.nodes["ocs-a"].ready)
        self.assertEqual(self.p.nodes["ocs-b"].gy.fault_delay, 0.0)
        self.assertEqual(self.p.last_chaos, 0.0)

    async def test_index_references_content_versioned_assets(self) -> None:
        status, html = await self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertRegex(html.decode(), r'/static/app\.js\?v=[0-9a-f]{10}"')  # type: ignore[union-attr]
        req = Request("GET", "/static/app.js", {"v": ["x"]}, {}, b"", {})
        resp = await self.api.dispatch(req)
        self.assertIn("immutable", resp.headers.get("Cache-Control", ""))

    async def test_load_test_with_capture_and_tools(self) -> None:
        self.p.set_traffic(0)
        status, _ = await self.call("POST", "/api/load", {"sessions": 60, "concurrency": 10})
        self.assertEqual(status, 200)
        await self.wait_for(lambda: self.p.load_state["status"] in ("done", "failed"), timeout=30)
        state = self.p.load_state
        self.assertEqual(state["status"], "done", state.get("error"))
        self.assertEqual(state["report"]["success_ratio"], 1.0)
        self.assertEqual(state["analysis"]["diameter"]["decode_errors"], 0)
        status, pcap = await self.call("GET", "/api/load/pcap")
        self.assertEqual(status, 200)
        self.assertEqual(pcap[:4], b"\xd4\xc3\xb2\xa1")  # type: ignore[index]

        _, ra = await self.call("GET", "/api/ra")
        self.assertEqual(ra["mismatch_count"], 0, ra)  # type: ignore[index]
        _, probe = await self.call("GET", "/api/netprobe", query="target=dra&count=2")
        self.assertEqual(probe["exit_code"], 0)  # type: ignore[index]
        _, probe = await self.call("GET", "/api/netprobe", query="target=closed&count=1")
        self.assertEqual(probe["exit_code"], 3)  # type: ignore[index]
        _, vendor = await self.call("GET", "/api/vendor-sla", query="period=2026-11")
        self.assertEqual(vendor["credit_amount"], 22500.0)  # type: ignore[index]
        _, doctor = await self.call("GET", "/api/oracle-doctor")
        self.assertTrue(any(f["severity"] == "CRITICAL" for f in doctor["findings"]))  # type: ignore[index]
        status, metrics = await self.call("GET", "/api/metrics/dra")
        self.assertIn(b"dra_requests_total", metrics)  # type: ignore[operator]
        _, catalog = await self.call("GET", "/api/catalog")
        self.assertEqual(catalog["currency"], "BRL")  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
