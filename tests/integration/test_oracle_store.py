"""OracleStore against a real database (CI job oracle-integration: Oracle Database 23ai Free).

Needs the schema and demo seed from db/oracle/schema applied, and OCS_ORACLE_DSN,
OCS_ORACLE_USER and OCS_ORACLE_PASSWORD in the environment. Skipped otherwise, so the
regular test run (and `python -m unittest`) never needs a database or the oracledb driver.

Every test works on deltas and unique session ids, so the suite can run repeatedly against
the same database.
"""

import os
import tempfile
import unittest
import uuid

from ocs.charging.models import Outcome, RequestType, UnitRequest, utc_now
from ocs.charging.system import OnlineChargingSystem
from ocs.store.base import ConcurrencyError
from tests.helpers import POOR, RICH, ccr, load_plan

try:  # marker for `pytest -m oracle`; plain unittest runs do not need pytest
    import pytest

    pytestmark = pytest.mark.oracle
except ImportError:  # pragma: no cover
    pass

DSN = os.environ.get("OCS_ORACLE_DSN")


@unittest.skipUnless(DSN, "OCS_ORACLE_DSN not set: no Oracle database for integration tests")
class OracleStoreIntegrationTests(unittest.TestCase):
    store = None

    @classmethod
    def setUpClass(cls) -> None:
        from ocs.store.oracle import OracleStore

        cls.store = OracleStore(
            DSN, os.environ["OCS_ORACLE_USER"], os.environ["OCS_ORACLE_PASSWORD"], pool_min=1, pool_max=4
        )

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def ledger(self, session_id: str) -> list[tuple[str, str, int]]:
        with self.store._conn() as conn:  # type: ignore[union-attr]
            cur = conn.cursor()
            cur.execute(
                "SELECT reason, bucket_id, delta FROM ledger WHERE session_id = :s ORDER BY ledger_id",
                {"s": session_id},
            )
            return [(str(r[0]), str(r[1]), int(r[2])) for r in cur.fetchall()]

    def test_ping_and_lookup_by_imsi(self) -> None:
        self.assertTrue(self.store.ping())  # type: ignore[union-attr]
        sub = self.store.find_subscriber("001010000000001")  # type: ignore[union-attr]
        assert sub is not None
        self.assertEqual(sub.id, RICH)

    def test_data_session_reserves_commits_and_releases_in_oracle(self) -> None:
        store = self.store
        assert store is not None
        ocs = OnlineChargingSystem(
            load_plan(), store, node="ocs-it", data_dir=self.tmp.name, validity_time=600
        )
        self.addCleanup(ocs.close)
        before = store.load(RICH)
        allowance_before = before.buckets["data-30d"].amount
        sid = f"it.ocs.lab;{uuid.uuid4().hex}"
        I, U, T = RequestType.INITIAL, RequestType.UPDATE, RequestType.TERMINATION  # noqa: E741 - CCR-I/U/T

        r = ocs.charge_session(ccr(sid, RICH, I, 0, [UnitRequest(100)], utc_now()))
        self.assertEqual(r.outcome, Outcome.SUCCESS)
        granted = r.units[0].granted
        opened = store.load(RICH)
        self.assertGreater(opened.version, before.version)
        self.assertTrue(any(res.session_id == sid for res in opened.reservations.values()))
        self.assertGreaterEqual(opened.buckets["data-30d"].reserved, granted)

        ocs.charge_session(ccr(sid, RICH, U, 1, [UnitRequest(100, used=3_000_000)], utc_now()))
        r = ocs.charge_session(ccr(sid, RICH, T, 2, [UnitRequest(100, used=1_000)], utc_now()))
        self.assertEqual(r.outcome, Outcome.SUCCESS)

        after = store.load(RICH)
        self.assertEqual(after.buckets["data-30d"].amount, allowance_before - 3_001_000)
        self.assertFalse(any(res.session_id == sid for res in after.reservations.values()))
        debits = [(bucket, delta) for reason, bucket, delta in self.ledger(sid) if reason == "DEBIT"]
        self.assertEqual(sum(delta for _, delta in debits), -3_001_000)
        self.assertEqual({bucket for bucket, _ in debits}, {"data-30d"})

    def test_stale_version_is_rejected_and_rolled_back(self) -> None:
        store = self.store
        assert store is not None
        first, second = store.load(POOR), store.load(POOR)
        self.assertEqual(first.version, second.version)
        store.save(first, first.version, [])
        second.buckets["main"].amount += 1_000_000  # would be a free top-up if it slipped through
        with self.assertRaises(ConcurrencyError):
            store.save(second, second.version, [])
        current = store.load(POOR)
        self.assertEqual(current.version, first.version)
        self.assertEqual(current.buckets["main"].amount, first.buckets["main"].amount)


if __name__ == "__main__":
    unittest.main()
