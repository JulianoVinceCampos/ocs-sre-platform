"""Operational tools: netprobe, revenue assurance, Oracle doctor/store (fake driver), SLO, vendor SLA."""

import asyncio
import contextlib
import io
import json
import socket
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ocs.charging.models import Account, Bucket, BucketKind, LedgerEntry, Subscriber
from ocs.diameter.peer import LocalIdentity, serve
from ocs.sre import slo, vendor_sla
from ocs.store.base import ConcurrencyError
from ocs.store.oracle import OracleStore, apply_schema, split_statements
from ocs.tools import netprobe, oracle_doctor
from ocs.tools.revenue_assurance import reconcile

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class NetprobeTests(unittest.IsolatedAsyncioTestCase):
    async def test_healthy_peer(self) -> None:
        server = await serve("127.0.0.1", 0, LocalIdentity("ocs-x.ocs.lab", "ocs.lab"), handler=None)
        port = server.sockets[0].getsockname()[1]
        try:
            r = await netprobe.probe(f"127.0.0.1:{port}", count=3, interval=0.01)
        finally:
            server.close()
        self.assertEqual(r.exit_code, netprobe.EXIT_OK, r.verdict)
        self.assertEqual(r.cea["origin_host"], "ocs-x.ocs.lab")
        self.assertTrue(r.cea["supports_credit_control"])
        self.assertEqual(len(r.dwr_rtt_ms), 3)
        self.assertIn("dwr_summary_ms", r.to_dict())

    async def test_closed_port_is_refused(self) -> None:
        r = await netprobe.probe(f"127.0.0.1:{free_port()}", count=1)
        self.assertEqual(r.exit_code, netprobe.EXIT_REFUSED)

    async def test_unresolvable_name(self) -> None:
        r = await netprobe.probe("ocs.does-not-exist.invalid:3868", count=1, timeout=2)
        self.assertEqual(r.exit_code, netprobe.EXIT_DNS)

    async def test_tcp_ok_but_no_cea(self) -> None:
        async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.read(65536)  # accept the CER and never answer

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            r = await netprobe.probe(f"127.0.0.1:{port}", count=1, timeout=0.5)
        finally:
            server.close()
        self.assertEqual(r.exit_code, netprobe.EXIT_CER)
        self.assertEqual(r.tcp[0]["status"], "ok")

    def test_bad_arguments_do_not_look_like_a_dns_failure(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            netprobe.main(["dra:3868", "--count", "many"])
        self.assertEqual(ctx.exception.code, netprobe.EXIT_USAGE)
        self.assertNotEqual(netprobe.EXIT_USAGE, netprobe.EXIT_DNS)


class RevenueAssuranceTests(unittest.TestCase):
    def write(self, path: Path, rows: list[dict[str, Any]]) -> None:
        path.mkdir(parents=True, exist_ok=True)
        (path / "x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_detects_mismatch_and_billing_without_debit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.write(
                d / "cdr",
                [
                    {"session_id": "a", "rating_group": 100, "charged_micros": 500},
                    {"session_id": "b", "rating_group": 100, "charged_micros": 300},
                    {"session_id": "c", "rating_group": 100, "charged_micros": 70},
                    {"session_id": "z", "rating_group": 999, "charged_micros": 0},
                ],
            )
            money = {"bucket_kind": "MONETARY", "rating_group": 100}
            self.write(
                d / "ledger",
                [
                    {**money, "session_id": "a", "delta": -500, "reason": "DEBIT"},
                    {**money, "session_id": "b", "delta": -250, "reason": "DEBIT"},
                    {**money, "session_id": "e", "delta": -10, "reason": "EXPIRY"},
                    {
                        "bucket_kind": "DATA",
                        "rating_group": 100,
                        "session_id": "a",
                        "delta": -9999,
                        "reason": "DEBIT",
                    },
                ],
            )
            r = reconcile(d / "cdr", d / "ledger")
        self.assertEqual(r["matched"], 2)  # a, and zero-rated z
        self.assertEqual([m["session_id"] for m in r["mismatches"]], ["b"])
        self.assertEqual([m["session_id"] for m in r["cdr_only"]], ["c"])
        self.assertEqual(r["difference_micros"], 870 - 750)


# ---------------------------------------------------------------------------------------
# Oracle with a fake DB-API driver
# ---------------------------------------------------------------------------------------
class FakeCursor:
    def __init__(self, db: "FakeDb") -> None:
        self.db = db
        self.rowcount = 0
        self.description: list[tuple[str]] = []
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None, **kw: Any) -> None:
        self.db.statements.append(sql)
        self.rowcount = 0
        if sql.startswith("UPDATE subscriber"):
            self.rowcount = 1 if kw["v"] == self.db.version else 0
        elif sql.startswith("SELECT reservation_id FROM reservation"):
            self._rows = []
        else:
            for key, (cols, rows) in self.db.canned.items():
                if key in sql:
                    self.description = [(c,) for c in cols]
                    self._rows = rows

    def executemany(self, sql: str, rows: list[dict[str, Any]]) -> None:
        self.db.statements.append(sql)
        self.db.batches.append((sql, rows))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class FakeDb:
    def __init__(self) -> None:
        self.version = 3
        self.statements: list[str] = []
        self.batches: list[tuple[str, list[dict[str, Any]]]] = []
        self.commits = self.rollbacks = 0
        self.canned: dict[str, tuple[list[str], list[tuple[Any, ...]]]] = {}

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    # pool interface
    def acquire(self) -> "FakeDb":
        return self

    def release(self, conn: object) -> None:
        return None


class OracleStoreTests(unittest.TestCase):
    def account(self) -> Account:
        acct = Account(Subscriber("5511990000001", "001010000000001"), version=3)
        acct.buckets["main"] = Bucket("main", BucketKind.MONETARY, 1_000_000)
        return acct

    def test_save_is_one_transaction_with_ledger(self) -> None:
        db = FakeDb()
        store = OracleStore("", "", "", pool=db)
        entry = LedgerEntry(
            datetime(2026, 11, 30, tzinfo=UTC),
            "5511990000001",
            "s1",
            None,
            "main",
            BucketKind.MONETARY,
            100,
            -100,
            1024,
            "DEBIT",
        )
        store.save(self.account(), 3, [entry])
        self.assertEqual((db.commits, db.rollbacks), (1, 0))
        self.assertTrue(db.statements[0].startswith("UPDATE subscriber SET version = version + 1"))
        ledger_rows = next(rows for sql, rows in db.batches if sql.startswith("INSERT INTO ledger"))
        self.assertIsNone(ledger_rows[0]["ts"].tzinfo)  # stored as naive UTC

    def test_version_conflict_rolls_back(self) -> None:
        db = FakeDb()
        store = OracleStore("", "", "", pool=db)
        with self.assertRaises(ConcurrencyError):
            store.save(self.account(), 2, [])
        self.assertEqual((db.commits, db.rollbacks), (0, 1))
        self.assertEqual(len(db.statements), 1)  # nothing written after the failed version check

    def test_split_statements(self) -> None:
        text = "CREATE TABLE t (x NUMBER)\n/\nBEGIN\n  NULL;\nEND;\n/\n-- trailing comment\n"
        self.assertEqual(split_statements(text), ["CREATE TABLE t (x NUMBER)", "BEGIN\n  NULL;\nEND;"])
        with self.assertRaises(ValueError):
            split_statements("SELECT 1 FROM dual\n")

    def test_apply_schema_runs_files_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "020_b.sql").write_text("CREATE INDEX b ON t(x)\n/\n")
            Path(tmp, "010_a.sql").write_text("CREATE TABLE t (x NUMBER)\n/\n")
            db = FakeDb()
            n = apply_schema(db, tmp, echo=lambda *_: None)
        self.assertEqual(n, 2)
        self.assertEqual(db.statements, ["CREATE TABLE t (x NUMBER)", "CREATE INDEX b ON t(x)"])


class OracleDoctorTests(unittest.TestCase):
    NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

    def test_heuristics(self) -> None:
        results = {
            "top_sql_elapsed": [
                {
                    "SQL_ID": "abc",
                    "PLAN_HASH_VALUE": 1,
                    "ELAPSED_MS_PER_EXEC": 80,
                    "BUFFER_GETS_PER_EXEC": 52000,
                    "ROWS_PER_EXEC": 1,
                    "SQL_TEXT": "SELECT * FROM reservation WHERE session_id = :1",
                },
                {
                    "SQL_ID": "abc",
                    "PLAN_HASH_VALUE": 2,
                    "ELAPSED_MS_PER_EXEC": 2,
                    "BUFFER_GETS_PER_EXEC": 5,
                    "ROWS_PER_EXEC": 1,
                    "SQL_TEXT": "SELECT * FROM reservation WHERE session_id = :1",
                },
            ],
            "wait_events_ash": [
                {"EVENT": "enq: TX - row lock contention", "WAIT_CLASS": "Application", "PCT": 55},
                {"EVENT": "CPU", "WAIT_CLASS": "CPU", "PCT": 30},
            ],
            "blocking_sessions": [
                {
                    "LVL": 1,
                    "SID": 10,
                    "SERIAL": 1,
                    "USERNAME": "OCS",
                    "BLOCKING_SESSION": None,
                    "EVENT": "SQL*Net message from client",
                    "SECONDS_IN_WAIT": 0,
                    "SQL_ID": None,
                    "OBJECT_NAME": "SUBSCRIBER",
                },
                {
                    "LVL": 2,
                    "SID": 11,
                    "SERIAL": 7,
                    "USERNAME": "OCS",
                    "BLOCKING_SESSION": 10,
                    "EVENT": "enq: TX - row lock contention",
                    "SECONDS_IN_WAIT": 42,
                    "SQL_ID": "x",
                    "OBJECT_NAME": "SUBSCRIBER",
                },
            ],
            "log_file_sync": [
                {"EVENT": "log file sync", "AVG_WAIT_MS": 12},
                {"EVENT": "log file parallel write", "AVG_WAIT_MS": 10},
            ],
            "tablespace_usage": [
                {"TABLESPACE_NAME": "OCS_DATA", "USED_MB": 9400, "MAX_MB": 10000, "USED_PCT": 94}
            ],
            "stale_reservations": [
                {"STATUS": "ACTIVE", "CNT": 320, "OLDEST_EXPIRES_AT": datetime(2026, 11, 30, 11, 0)}
            ],
        }
        findings = oracle_doctor.diagnose(results, self.NOW)
        titles = " | ".join(f.title for f in findings)
        self.assertEqual(findings[0].severity, "CRITICAL")
        self.assertIn("52,000 buffer gets", titles)
        self.assertIn("2 execution plans", titles)
        self.assertIn("row lock contention: 55.0%", titles)
        self.assertIn("blocks 1 session", titles)
        self.assertIn("OCS_DATA at 94.0%", titles)
        self.assertIn("320 reservations still ACTIVE", titles)
        redo = next(f for f in findings if f.area == "Redo")
        self.assertIn("redo storage latency", redo.detail)
        report = oracle_doctor.render_markdown(results, {}, findings, self.NOW)
        self.assertIn("## Achados", report)

    def test_collect_without_diagnostics_pack(self) -> None:
        db = FakeDb()
        db.canned["v$system_event"] = (
            ["EVENT", "WAIT_CLASS", "TOTAL_WAITS", "TIME_WAITED_MICRO"],
            [("log file sync", "Commit", 10, 1000)],
        )
        with tempfile.TemporaryDirectory() as tmp:
            for name in oracle_doctor.QUERIES:
                Path(tmp, f"{name}.sql").write_text(f"SELECT 1 AS {name.upper()} FROM dual\n/\n")
            results, errors = oracle_doctor.collect(db, tmp, diag_pack=False, sleep=lambda _: None)
        self.assertNotIn("wait_events_ash", results)
        self.assertIn("system_event_delta", results)
        self.assertEqual(errors, {})
        self.assertFalse(any("active_session_history" in s for s in db.statements))

    def test_repository_queries_follow_the_convention(self) -> None:
        folder = ROOT / "db" / "oracle" / "troubleshooting"
        if not folder.exists():
            self.skipTest("troubleshooting SQL not present")
        for name in oracle_doctor.QUERIES:
            statements = split_statements((folder / f"{name}.sql").read_text(encoding="utf-8"))
            self.assertEqual(len(statements), 1, name)
            self.assertNotRegex(statements[0].upper(), r"^\s*SET\s", name)


class SloTests(unittest.TestCase):
    def test_error_budget_projection(self) -> None:
        # 10 days into a 30-day window: 1M CCRs so far -> 3M expected, 0.05% allowed = 1500 bad.
        r = slo.error_budget(99.95, good=999_700, total=1_000_000, window_days=30, elapsed_days=10)
        self.assertAlmostEqual(r["allowed_bad_events"], 1500)
        self.assertAlmostEqual(r["budget_consumed"], 0.2)
        self.assertAlmostEqual(r["burn_rate"], 0.6)
        self.assertAlmostEqual(r["days_to_exhaustion"], 40)  # 1200 left at 30 bad/day

    def test_burn_alert_needs_both_windows(self) -> None:
        alerts = [slo.BurnAlert("1h", "5m", 14.4, "page")]
        self.assertTrue(slo.evaluate_burn_alerts({"1h": 20, "5m": 15}, alerts)[0]["firing"])
        self.assertFalse(
            slo.evaluate_burn_alerts({"1h": 20, "5m": 2}, alerts)[0]["firing"]
        )  # already recovered

    def test_report_and_gate_from_prometheus(self) -> None:
        config = slo.SloConfig.load(ROOT / "config" / "slo.toml")

        def fake_query(expr: str) -> float | None:
            total = "_count" in expr or ("result_code" not in expr and "_bucket" not in expr)
            window = expr.rsplit("[", 1)[1].split("]", maxsplit=1)[0]
            if total:
                return 100.0
            if "result_code" in expr:  # availability: bad events
                return 2.0 if window in ("5m", "1h") else 0.01
            return 99.5  # latency: good events

        report = slo.evaluate(config, fake_query)
        availability = next(r for r in report if r["slo"] == "ccr-availability")
        self.assertAlmostEqual(availability["burn_rates"]["1h"], 40.0)
        self.assertTrue(availability["alerts"][0]["firing"])
        reasons = slo.gate(report)
        self.assertTrue(any("paging" in r for r in reasons))


class VendorSlaTests(unittest.TestCase):
    def test_settlement_of_example_month(self) -> None:
        folder = ROOT / "examples" / "vendor-sla"
        contract = vendor_sla.Contract.load(folder / "contract.toml")
        incidents = vendor_sla.load_incidents(folder / "incidents-2026-11.csv")
        r = vendor_sla.settle(contract, incidents, "2026-11", now=datetime(2026, 12, 2, tzinfo=UTC))
        self.assertEqual(r["downtime_minutes"], 104.0)  # INC-1101 48 min + INC-1103 56 min
        self.assertAlmostEqual(r["availability_pct"], 99.7593, places=4)
        self.assertEqual(r["availability_credit_pct"], 10.0)
        self.assertEqual(r["breach_credit_pct"], 2.5)  # P1 late response, P2 late response + restore
        self.assertEqual(r["credit_amount"], 22_500.00)
        by_id = {i["id"]: i for i in r["incidents"]}
        self.assertEqual(by_id["INC-1104"]["credit_pct"], 0)  # announced maintenance
        self.assertTrue(by_id["INC-1107"]["open"])
        self.assertTrue(any("INC-1106" in item for item in r["review_items"]))
        self.assertIn("Crédito total", vendor_sla.render_markdown(r))

    def test_overlapping_outages_are_not_double_counted(self) -> None:
        t = datetime(2026, 11, 1, tzinfo=UTC)
        merged = vendor_sla.merge_intervals(
            [(t, t + timedelta(hours=1)), (t + timedelta(minutes=30), t + timedelta(hours=2))]
        )
        self.assertEqual(merged, [(t, t + timedelta(hours=2))])


if __name__ == "__main__":
    unittest.main()
