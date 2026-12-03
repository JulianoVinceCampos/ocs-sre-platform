"""End-to-end over real TCP: loadgen (PGW) -> DRA -> 2 OCS nodes sharing one balance store."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from ocs.charging.cdr import LedgerWriter
from ocs.charging.models import utc_now
from ocs.charging.seed import provision_memory_store
from ocs.diameter import constants as c
from ocs.diameter.codec import avp
from ocs.diameter.peer import LocalIdentity, build_ccr_base, connect
from ocs.dra.proxy import Dra, DraSettings
from ocs.server import OcsNode, OcsSettings
from ocs.store.memory import InMemoryStore
from ocs.tools.diameter_pcap import analyze
from ocs.tools.loadgen import LoadConfig, LoadGenerator
from ocs.tools.revenue_assurance import reconcile
from tests.helpers import CONFIG


async def http_post(port: int, path: str, payload: dict[str, object]) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    body = json.dumps(payload).encode()
    writer.write(
        f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )
    raw = await reader.read()
    writer.close()
    head, _, rest = raw.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    headers = dict(line.split(": ", 1) for line in lines[1:])
    return int(lines[0].split()[1]), headers, rest


class EndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.ledger = LedgerWriter(self.data / "ledger", "store")
        self.store = InMemoryStore(ledger_sink=self.ledger)
        provision_memory_store(self.store, utc_now(), CONFIG / "subscribers.toml", 20)
        self.nodes = []
        for name in ("ocs-a", "ocs-b"):
            settings = OcsSettings(
                origin_host=f"{name}.ocs.lab",
                diameter_listen="127.0.0.1:0",
                http_listen="127.0.0.1:0" if name == "ocs-a" else "",
                admin_listen="127.0.0.1:0",
                tariff_file=str(CONFIG / "tariffs.toml"),
                data_dir=str(self.data),
                housekeeping_interval=0.2,
                drain_seconds=1,
            )
            node = OcsNode(settings, store=self.store)
            await node.start()
            self.nodes.append(node)
        self.dra = Dra(
            DraSettings(
                origin_host="dra-1.ocs.lab",
                listen="127.0.0.1:0",
                admin_listen="",
                upstreams=[f"127.0.0.1:{n.diameter_port}" for n in self.nodes],
                discovery_interval=0.2,
                watchdog_interval=1.0,
            )
        )
        await self.dra.start()
        await self.wait_for(lambda: sum(1 for u in self.dra.upstreams.values() if u.is_open) == 2)

    async def asyncTearDown(self) -> None:
        await self.dra.stop()
        for node in self.nodes:
            await node.stop(drain=False)
            node.ocs.close()
            node.ledger.close()
        self.ledger.close()
        self.tmp.cleanup()

    async def wait_for(self, predicate, timeout: float = 5.0) -> None:  # type: ignore[no-untyped-def]
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate():
            if asyncio.get_running_loop().time() > deadline:
                self.fail("condition not reached in time")
            await asyncio.sleep(0.05)

    def load(self, sessions: int, pcap: Path | None = None) -> LoadGenerator:
        return LoadGenerator(
            LoadConfig(
                target=f"127.0.0.1:{self.dra.port}",
                sessions=sessions,
                concurrency=8,
                updates=2,
                subscribers=20,
                sms_ratio=0.25,
                roaming_ratio=0.2,
                pcap=str(pcap) if pcap else None,
                seed=7,
            )
        )

    async def test_load_through_dra_and_pcap_analysis(self) -> None:
        pcap = self.data / "gy.pcap"
        report = await self.load(80, pcap).run()
        self.assertGreater(report.requests, 150)
        self.assertEqual(report.transport_errors, 0)
        self.assertEqual(report.success_ratio, 1.0)
        # Both OCS nodes served traffic (subscriber affinity spreads the 20 subscribers).
        served = {n.name: n.metrics.diameter_requests for n in self.nodes}
        for name, counter in served.items():
            total = sum(
                counter.value(command="CCR", request_type=t, result_code="2001")
                for t in ("INITIAL", "UPDATE", "TERMINATION", "EVENT")
            )
            self.assertGreater(total, 0, f"{name} got no traffic")

        analysis = analyze(pcap)
        self.assertEqual(analysis["diameter"]["decode_errors"], 0)
        self.assertEqual(analysis["diameter"]["unanswered"], 0)
        self.assertEqual(
            sum(analysis["latency_ms"][k]["count"] for k in analysis["latency_ms"] if k.startswith("CCR")),
            report.requests,
        )
        self.assertEqual(
            set(analysis["origin_hosts"]) & {"ocs-a.ocs.lab", "ocs-b.ocs.lab"},
            {"ocs-a.ocs.lab", "ocs-b.ocs.lab"},
        )

        await asyncio.sleep(0.1)
        for node in self.nodes:
            node.ocs.cdr.close()  # type: ignore[union-attr]
        self.ledger.close()
        ra = reconcile(self.data / "cdr", self.data / "ledger")
        self.assertEqual(ra["mismatches"], [], ra)
        self.assertGreater(ra["sessions"], 0)

    async def test_failover_when_a_node_crashes(self) -> None:
        await self.nodes[1].stop(drain=False)
        await self.wait_for(lambda: sum(1 for u in self.dra.upstreams.values() if u.is_open) == 1)
        report = await self.load(30).run()
        self.assertEqual(report.success_ratio, 1.0)  # every subscriber rehashed to the survivor

    async def test_destination_host_pinned_to_dead_node_gets_3002(self) -> None:
        identity = LocalIdentity("pgw-test.client.lab", "client.lab")
        conn = await connect("127.0.0.1", self.dra.port, identity)
        await self.nodes[1].stop(drain=False)
        await self.wait_for(lambda: sum(1 for u in self.dra.upstreams.values() if u.is_open) == 1)
        msg = build_ccr_base(
            "s;1;2", identity, "ocs.lab", c.CCRequestType.UPDATE_REQUEST, 1, destination_host="ocs-b.ocs.lab"
        )
        msg.append(
            avp(
                "Subscription-Id",
                [avp("Subscription-Id-Type", 0), avp("Subscription-Id-Data", "5511991000001")],
            )
        )
        ans = await conn.request(msg)
        self.assertEqual(ans.result_code, c.ResultCode.UNABLE_TO_DELIVER)
        self.assertTrue(ans.is_error)
        await conn.close()

    async def test_missing_avp_and_routing_loop_are_protocol_errors(self) -> None:
        identity = LocalIdentity("pgw-test.client.lab", "client.lab")
        conn = await connect("127.0.0.1", self.dra.port, identity)
        subscription = avp(
            "Subscription-Id", [avp("Subscription-Id-Type", 0), avp("Subscription-Id-Data", "5511991000001")]
        )

        # RFC 4006 / RFC 6733 7.5: CCR without Subscription-Id -> 5005, Failed-AVP names it.
        msg = build_ccr_base(
            "pgw-test.client.lab;5;5", identity, "ocs.lab", c.CCRequestType.INITIAL_REQUEST, 0
        )
        ans = await conn.request(msg)
        self.assertEqual(ans.result_code, c.ResultCode.MISSING_AVP)
        failed = ans.find("Failed-AVP")
        assert failed is not None
        self.assertIsNotNone(failed.find("Subscription-Id"))

        # RFC 6733 6.1.3: the DRA's own identity already in Route-Record -> 3005, never forwarded.
        served_before = sum(n.metrics.diameter_requests.total() for n in self.nodes)
        msg = build_ccr_base(
            "pgw-test.client.lab;6;6", identity, "ocs.lab", c.CCRequestType.INITIAL_REQUEST, 0
        )
        msg.append(subscription)
        msg.append(avp("Route-Record", "dra-1.ocs.lab"))
        ans = await conn.request(msg)
        self.assertEqual(ans.result_code, c.ResultCode.LOOP_DETECTED)
        self.assertTrue(ans.is_error)
        self.assertEqual(sum(n.metrics.diameter_requests.total() for n in self.nodes), served_before)
        await conn.close()

    async def test_processing_failure_is_answered_5012_and_counted_in_the_sli(self) -> None:
        def boom(_msg):  # type: ignore[no-untyped-def]
            raise OSError("No space left on device: var/cdr")

        for node in self.nodes:
            node.gy.process = boom  # type: ignore[method-assign]
        identity = LocalIdentity("pgw-test.client.lab", "client.lab")
        conn = await connect("127.0.0.1", self.dra.port, identity)
        msg = build_ccr_base(
            "pgw-test.client.lab;7;7", identity, "ocs.lab", c.CCRequestType.INITIAL_REQUEST, 0
        )
        msg.append(
            avp(
                "Subscription-Id",
                [avp("Subscription-Id-Type", 0), avp("Subscription-Id-Data", "5511991000001")],
            )
        )
        ans = await conn.request(msg)
        await conn.close()
        self.assertEqual(ans.result_code, c.ResultCode.UNABLE_TO_COMPLY)
        failed = sum(
            n.metrics.diameter_requests.value(command="CCR", request_type="INITIAL", result_code="5012")
            for n in self.nodes
        )
        self.assertEqual(failed, 1)

    async def test_nchf_converged_charging(self) -> None:
        port = self.nodes[0].http_ports["nchf"]
        base = "/nchf-convergedcharging/v3/chargingdata"
        create = {
            "subscriberIdentifier": "imsi-001010000000001",
            "invocationSequenceNumber": 0,
            "multipleUnitUsage": [{"ratingGroup": 100, "requestedUnit": {}}],
        }
        status, headers, body = await http_post(port, base, create)
        self.assertEqual(status, 201)
        info = json.loads(body)["multipleUnitInformation"][0]
        self.assertEqual(info["resultCode"], "SUCCESS")
        self.assertEqual(info["grantedUnit"]["totalVolume"], 10 * 1024 * 1024)
        location = headers["Location"]
        update = {
            "subscriberIdentifier": "imsi-001010000000001",
            "invocationSequenceNumber": 1,
            "multipleUnitUsage": [
                {"ratingGroup": 100, "requestedUnit": {}, "usedUnitContainer": [{"totalVolume": 4_000_000}]}
            ],
        }
        status, _, _ = await http_post(port, location + "/update", update)
        self.assertEqual(status, 200)
        release = {
            "subscriberIdentifier": "imsi-001010000000001",
            "invocationSequenceNumber": 2,
            "multipleUnitUsage": [{"ratingGroup": 100, "usedUnitContainer": [{"totalVolume": 1000}]}],
        }
        status, _, _ = await http_post(port, location + "/release", release)
        self.assertEqual(status, 204)
        status, _, body = await http_post(port, base, {**create, "subscriberIdentifier": "imsi-999"})
        self.assertEqual((status, json.loads(body)["cause"]), (404, "USER_UNKNOWN"))


if __name__ == "__main__":
    unittest.main()
