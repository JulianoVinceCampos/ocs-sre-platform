import random
import threading
import time
import unittest
from collections import defaultdict

from ocs.charging.abmf import Abmf
from ocs.charging.models import BucketKind, LedgerEntry, Outcome, RatingContext
from ocs.charging.rating import RatingEngine
from ocs.charging.seed import provision_memory_store
from ocs.store.memory import InMemoryStore
from tests.helpers import CONFIG, MIB, MONDAY_PEAK, POOR, RICH, SYNTH0, MutableClock, load_plan


class AbmfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = MutableClock(MONDAY_PEAK)
        self.store = InMemoryStore()
        provision_memory_store(self.store, self.clock(), CONFIG / "subscribers.toml", 3)
        self.abmf = Abmf(self.store, self.clock)
        self.rf = RatingEngine(load_plan())

    def pricing(self, rg: int):  # type: ignore[no-untyped-def]
        return self.rf.rate(rg, RatingContext(timestamp=self.clock()))

    def bucket(self, sub: str, bucket_id: str):  # type: ignore[no-untyped-def]
        return self.store.load(sub).buckets[bucket_id]

    def test_allowance_first_then_money(self) -> None:
        p = self.pricing(100)
        res = self.abmf.reserve(SYNTH0, "s1", p, 600 * MIB, ttl_seconds=60)  # pack has 500 MiB
        self.assertEqual(res.outcome, Outcome.SUCCESS)
        self.assertEqual(res.granted, 600 * MIB)
        self.assertFalse(res.final_unit)
        self.assertEqual(self.bucket(SYNTH0, "data-30d").reserved, 500 * MIB)
        self.assertEqual(self.bucket(SYNTH0, "main").reserved, p.cost(100 * MIB))  # R$ 4.00

    def test_commit_debits_used_and_releases_the_rest(self) -> None:
        p = self.pricing(100)
        res = self.abmf.reserve(SYNTH0, "s1", p, 10 * MIB, ttl_seconds=60)
        assert res.reservation is not None
        debit = self.abmf.commit(SYNTH0, res.reservation.id, 3 * MIB, p, "s1")
        self.assertEqual(debit.allowance_units, 3 * MIB)
        self.assertEqual(debit.charged_micros, 0)
        data = self.bucket(SYNTH0, "data-30d")
        self.assertEqual((data.amount, data.reserved), (497 * MIB, 0))
        self.assertEqual(self.store.active_reservations(), 0)

    def test_partial_grant_sets_final_unit(self) -> None:
        p = self.pricing(100)
        res = self.abmf.reserve(POOR, "s1", p, 50 * MIB, ttl_seconds=60)
        self.assertEqual(res.outcome, Outcome.SUCCESS)
        self.assertTrue(res.final_unit)
        self.assertEqual(res.granted, int(12.5 * MIB))  # R$ 0.50 at R$ 0.04/MiB
        again = self.abmf.reserve(POOR, "s2", p, MIB, ttl_seconds=60)
        self.assertEqual(again.outcome, Outcome.CREDIT_LIMIT_REACHED)

    def test_overusage_is_measured_not_hidden(self) -> None:
        p = self.pricing(100)
        res = self.abmf.reserve(POOR, "s1", p, 50 * MIB, ttl_seconds=60)
        assert res.reservation is not None
        debit = self.abmf.commit(POOR, res.reservation.id, 20 * MIB, p, "s1")
        self.assertEqual(debit.units_covered, int(12.5 * MIB))
        self.assertEqual(debit.overusage, int(7.5 * MIB))
        self.assertEqual(self.bucket(POOR, "main").amount, 0)

    def test_expired_reservation_is_returned_to_balance(self) -> None:
        p = self.pricing(100)
        res = self.abmf.reserve(POOR, "s1", p, 5 * MIB, ttl_seconds=30)
        assert res.reservation is not None
        self.assertEqual(self.abmf.expire(), [])
        self.clock.advance(31)
        expired = self.abmf.expire()
        self.assertEqual([r.id for r in expired], [res.reservation.id])
        self.assertEqual(self.bucket(POOR, "main").reserved, 0)
        self.assertEqual(self.store.ledger[-1].reason, "EXPIRY")
        # A late CCR-U after expiry still charges from the available balance.
        late = self.abmf.commit(POOR, res.reservation.id, MIB, p, "s1")
        self.assertEqual(late.charged_micros, 40_000)

    def test_direct_debit_is_all_or_nothing(self) -> None:
        sms = self.pricing(400)
        self.assertEqual(self.abmf.direct_debit(RICH, "e1", sms, 1).allowance_units, 1)  # bundle first
        self.assertEqual(self.bucket(RICH, "sms-100").amount, 99)
        broke = self.abmf.direct_debit("5511990000004", "e2", sms, 1)
        self.assertEqual(broke.units_covered, 0)
        self.assertEqual(self.bucket("5511990000004", "main").amount, 0)

    def test_refund_goes_to_main_wallet(self) -> None:
        before = self.bucket(SYNTH0, "main").amount
        self.abmf.refund(SYNTH0, "r1", 400, 390_000)
        self.assertEqual(self.bucket(SYNTH0, "main").amount, before + 390_000)


class AbmfInvariantTests(unittest.TestCase):
    """Randomized model test: whatever the sequence of operations, money is conserved."""

    def test_random_operation_sequences_preserve_invariants(self) -> None:
        rng = random.Random(32296)
        clock = MutableClock(MONDAY_PEAK)
        store = InMemoryStore()
        provision_memory_store(store, clock(), CONFIG / "subscribers.toml", 4)
        abmf = Abmf(store, clock)
        rf = RatingEngine(load_plan())
        subscribers = ["5511990000001", "5511990000002", "5511991000000", "5511991000003"]
        initial = {s: {b.id: b.amount for b in store.load(s).buckets.values()} for s in subscribers}
        open_res: list[tuple[str, str, int]] = []

        for step in range(1500):
            clock.advance(rng.uniform(0, 5))
            sub = rng.choice(subscribers)
            rg = rng.choice([100, 101, 300, 400, 999])
            p = rf.rate(
                rg, RatingContext(timestamp=clock(), serving_plmn=rng.choice([None, "72405", "72201"]))
            )
            op = rng.random()
            if op < 0.45:
                res = abmf.reserve(
                    sub, f"s{step}", p, rng.randint(1, 20 * MIB if rg < 300 else 400), rng.randint(5, 60)
                )
                if res.reservation:
                    open_res.append((sub, res.reservation.id, rg))
            elif op < 0.75 and open_res:
                s, rid, rg2 = open_res.pop(rng.randrange(len(open_res)))
                p2 = rf.rate(rg2, RatingContext(timestamp=clock()))
                abmf.commit(s, rid, rng.randint(0, 25 * MIB if rg2 < 300 else 500), p2, "x")
            elif op < 0.85 and open_res:
                s, rid, _ = open_res.pop(rng.randrange(len(open_res)))
                abmf.release(s, rid)
            elif op < 0.92:
                abmf.direct_debit(sub, f"e{step}", rf.rate(400, RatingContext(timestamp=clock())), 1)
            else:
                abmf.expire()
            self._check(store, subscribers, initial, store.ledger)

    def _check(
        self,
        store: InMemoryStore,
        subscribers: list[str],
        initial: dict[str, dict[str, int]],
        ledger: list[LedgerEntry],
    ) -> None:
        moved: dict[tuple[str, str], int] = defaultdict(int)
        for e in ledger:
            moved[(e.subscriber_id, e.bucket_id)] += e.delta
        for sub in subscribers:
            acct = store.load(sub)
            reserved_by_allocs: dict[str, int] = defaultdict(int)
            for res in acct.reservations.values():
                for a in res.allocations:
                    reserved_by_allocs[a.bucket_id] += a.units
            for b in acct.buckets.values():
                self.assertGreaterEqual(b.amount, 0)
                self.assertGreaterEqual(b.reserved, 0)
                self.assertLessEqual(b.reserved, b.amount)
                self.assertEqual(b.reserved, reserved_by_allocs[b.id], f"{sub}/{b.id} reserved drift")
                # Conservation: balance now == initial + sum(ledger deltas). No money appears or vanishes.
                self.assertEqual(
                    b.amount, initial[sub][b.id] + moved[(sub, b.id)], f"{sub}/{b.id} ledger drift"
                )


class InterleavingStore(InMemoryStore):
    """Yields the GIL between load and save so concurrent read-modify-write really races."""

    def load(self, subscriber_id: str):  # type: ignore[no-untyped-def]
        account = super().load(subscriber_id)
        time.sleep(0.0002)
        return account


class AbmfConcurrencyTests(unittest.TestCase):
    def test_parallel_debits_on_one_account_never_overspend(self) -> None:
        clock = MutableClock(MONDAY_PEAK)
        store = InterleavingStore()
        provision_memory_store(store, clock(), CONFIG / "subscribers.toml", 0)
        abmf = Abmf(store, clock, max_retries=500)
        # SMS roaming in Mercosul: R$ 0.99 each. RICH has 100 SMS in the bundle, then R$ 50.00.
        p = RatingEngine(load_plan()).rate(400, RatingContext(timestamp=clock(), serving_plmn="72201"))
        successes: list[int] = []
        lock = threading.Lock()

        def worker() -> None:
            for _ in range(40):
                d = abmf.direct_debit(RICH, "evt", p, 1)
                if d.units_covered:
                    with lock:
                        successes.append(d.charged_micros)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        acct = store.load(RICH)
        sms = acct.buckets["sms-100"]
        main = acct.buckets["main"]
        paid = [m for m in successes if m > 0]
        self.assertEqual(sms.amount, 0)  # 100 from the bundle
        self.assertEqual(len(successes), 100 + len(paid))
        self.assertEqual(main.amount, 50_000_000 - sum(paid))
        self.assertEqual(len(paid), 50_000_000 // 990_000)  # every affordable SMS, not one more
        self.assertGreaterEqual(main.amount, 0)
        self.assertEqual(sum(1 for e in store.ledger if e.bucket_kind is BucketKind.MONETARY), len(paid))
        self.assertGreater(abmf.conflicts, 0)  # optimistic concurrency actually exercised


if __name__ == "__main__":
    unittest.main()
