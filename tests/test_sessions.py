import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from ocs.charging.models import (
    EventAction,
    EventRequest,
    Outcome,
    RatingContext,
    RequestType,
    UnitRequest,
)
from tests.helpers import (
    BROKE,
    MIB,
    MONDAY_PEAK,
    POOR,
    RICH,
    SATURDAY_OFFPEAK,
    SUSPENDED,
    SYNTH0,
    ccr,
    make_ocs,
)

I, U, T = RequestType.INITIAL, RequestType.UPDATE, RequestType.TERMINATION  # noqa: E741 - CCR-I/U/T


class DataSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ocs, self.store, self.clock, self.obs = make_ocs(data_dir=Path(self.tmp.name))

    def tearDown(self) -> None:
        self.ocs.close()
        self.tmp.cleanup()

    def cdrs(self) -> list[dict[str, object]]:
        rows = []
        for f in sorted((Path(self.tmp.name) / "cdr").glob("*.jsonl")):
            rows += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()]
        return rows

    def test_full_session_initial_update_termination(self) -> None:
        now = self.clock()
        r = self.ocs.charge_session(ccr("s1", RICH, I, 0, [UnitRequest(100)], now))
        self.assertEqual(r.outcome, Outcome.SUCCESS)
        unit = r.units[0]
        self.assertEqual(unit.granted, 10 * MIB)
        self.assertEqual(unit.validity_time, 600)
        self.assertEqual(unit.quota_threshold, 2 * MIB)  # 20 % of the grant
        self.assertFalse(unit.final_unit)

        self.clock.advance(30)
        r = self.ocs.charge_session(ccr("s1", RICH, U, 1, [UnitRequest(100, used=10 * MIB)], self.clock()))
        self.assertEqual(r.units[0].granted, 10 * MIB)
        self.clock.advance(30)
        r = self.ocs.charge_session(
            ccr("s1", RICH, T, 2, [UnitRequest(100, used=3 * MIB, request_units=False)], self.clock())
        )
        self.assertEqual(r.outcome, Outcome.SUCCESS)
        self.assertEqual(self.ocs.active_sessions, 0)
        self.assertEqual(self.store.active_reservations(), 0)
        data = self.store.load(RICH).buckets["data-30d"]
        self.assertEqual(data.amount, 1024 * MIB - 13 * MIB)  # paid by the data pack, not money
        [cdr] = self.cdrs()
        self.assertEqual(cdr["units_used"], 13 * MIB)
        self.assertEqual(cdr["charged_micros"], 0)
        self.assertEqual(cdr["cause"], "NORMAL")
        self.assertEqual(cdr["updates"], 1)

    def test_retransmitted_update_is_not_charged_twice(self) -> None:
        now = self.clock()
        self.ocs.charge_session(ccr("s1", SYNTH0, I, 0, [UnitRequest(101)], now))  # RG 101 -> money
        update = ccr("s1", SYNTH0, U, 1, [UnitRequest(101, used=5 * MIB)], now)
        first = self.ocs.charge_session(update)
        balance = self.store.load(SYNTH0).buckets["main"].amount
        again = self.ocs.charge_session(update)
        self.assertTrue(again.duplicate)
        self.assertEqual(again.units[0].granted, first.units[0].granted)
        self.assertEqual(self.store.load(SYNTH0).buckets["main"].amount, balance)
        self.assertEqual(self.obs.duplicates, 1)

    def test_retransmitted_termination_after_close(self) -> None:
        now = self.clock()
        self.ocs.charge_session(ccr("s1", RICH, I, 0, [UnitRequest(100)], now))
        term = ccr("s1", RICH, T, 1, [UnitRequest(100, used=1, request_units=False)], now)
        self.assertEqual(self.ocs.charge_session(term).outcome, Outcome.SUCCESS)
        dup = self.ocs.charge_session(term)
        self.assertEqual(dup.outcome, Outcome.SUCCESS)
        self.assertTrue(dup.duplicate)

    def test_sequence_and_session_errors(self) -> None:
        now = self.clock()
        self.ocs.charge_session(ccr("s1", RICH, I, 0, [UnitRequest(100)], now))
        self.ocs.charge_session(ccr("s1", RICH, U, 2, [UnitRequest(100, used=1)], now))
        late = self.ocs.charge_session(ccr("s1", RICH, U, 1, [UnitRequest(100, used=1)], now))
        self.assertEqual(late.outcome, Outcome.OUT_OF_SEQUENCE)
        ghost = self.ocs.charge_session(ccr("nope", RICH, U, 1, [UnitRequest(100)], now))
        self.assertEqual(ghost.outcome, Outcome.UNKNOWN_SESSION)

    def test_subscriber_state_outcomes(self) -> None:
        now = self.clock()
        cases = {
            "5599999999999": Outcome.USER_UNKNOWN,
            SUSPENDED: Outcome.END_USER_SERVICE_DENIED,
            BROKE: Outcome.CREDIT_LIMIT_REACHED,
        }
        for key, expected in cases.items():
            with self.subTest(subscriber=key):
                r = self.ocs.charge_session(ccr(f"s-{key}", key, I, 0, [UnitRequest(100)], now))
                self.assertEqual(r.outcome, expected)
        self.assertEqual(self.ocs.active_sessions, 0)  # rejected sessions keep no state

    def test_lookup_by_imsi(self) -> None:
        r = self.ocs.charge_session(ccr("s1", "001010000000001", I, 0, [UnitRequest(100)], self.clock()))
        self.assertEqual(r.outcome, Outcome.SUCCESS)

    def test_final_unit_then_overusage_is_reported(self) -> None:
        now = self.clock()
        r = self.ocs.charge_session(ccr("s1", POOR, I, 0, [UnitRequest(100, requested=50 * MIB)], now))
        self.assertTrue(r.units[0].final_unit)
        self.assertIsNone(r.units[0].quota_threshold)
        r = self.ocs.charge_session(ccr("s1", POOR, U, 1, [UnitRequest(100, used=20 * MIB)], now))
        self.assertEqual(r.units[0].outcome, Outcome.CREDIT_LIMIT_REACHED)
        self.assertEqual(self.obs.overusage, [("data", int(7.5 * MIB))])

    def test_multiple_rating_groups_and_zero_rating(self) -> None:
        now = self.clock()
        units = [UnitRequest(100), UnitRequest(101), UnitRequest(999), UnitRequest(12345)]
        r = self.ocs.charge_session(ccr("s1", SYNTH0, I, 0, units, now))
        self.assertEqual(r.outcome, Outcome.SUCCESS)
        by_rg = {u.rating_group: u for u in r.units}
        self.assertEqual(by_rg[12345].outcome, Outcome.RATING_FAILED)
        self.assertEqual(by_rg[999].granted, 5 * MIB)
        r = self.ocs.charge_session(
            ccr("s1", SYNTH0, T, 1, [UnitRequest(999, used=100 * MIB, request_units=False)], now)
        )
        self.assertEqual(
            self.store.load(SYNTH0).buckets["main"].amount, 20_000_000
        )  # zero-rated, others released

    def test_validity_capped_at_tariff_change(self) -> None:
        before_switch = datetime(2026, 11, 30, 22, 59, tzinfo=UTC)  # 19:59 local
        self.clock.now = before_switch
        r = self.ocs.charge_session(ccr("s1", SYNTH0, I, 0, [UnitRequest(101)], before_switch))
        self.assertEqual(r.units[0].validity_time, 60)
        self.assertEqual(r.units[0].tariff_time_change, datetime(2026, 11, 30, 23, 0, tzinfo=UTC))

    def test_voice_incremental_rating_across_updates(self) -> None:
        self.clock.now = SATURDAY_OFFPEAK
        now = self.clock()
        self.ocs.charge_session(ccr("call", SYNTH0, I, 0, [UnitRequest(300)], now))
        self.ocs.charge_session(ccr("call", SYNTH0, U, 1, [UnitRequest(300, used=20)], now))
        self.ocs.charge_session(
            ccr("call", SYNTH0, T, 2, [UnitRequest(300, used=20, request_units=False)], now)
        )
        # 40 s at 30/6 = 42 s billed at R$ 0.99/min = R$ 0.693 (not 2 x 30 s = R$ 0.99)
        self.assertEqual(self.store.load(SYNTH0).buckets["main"].amount, 20_000_000 - 693_000)
        [cdr] = self.cdrs()
        self.assertEqual(cdr["charged_micros"], 693_000)

    def test_sweeper_expires_reservations_and_closes_idle_sessions(self) -> None:
        now = self.clock()
        self.ocs.charge_session(ccr("s1", SYNTH0, I, 0, [UnitRequest(101)], now))
        self.assertEqual(self.store.active_reservations(), 1)
        self.clock.advance(631)  # validity 600 + grace 30
        expired, closed = self.ocs.housekeeping()
        self.assertEqual((expired, closed), (1, 0))
        self.assertEqual(self.store.load(SYNTH0).buckets["main"].reserved, 0)
        self.clock.advance(1300)
        expired, closed = self.ocs.housekeeping()
        self.assertEqual(closed, 1)
        self.assertEqual(self.cdrs()[0]["cause"], "SESSION_TIMEOUT")


class EventChargingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ocs, self.store, self.clock, self.obs = make_ocs(start=MONDAY_PEAK)

    def event(self, key: str, action: EventAction, number: int = 0, sid: str = "sms-1") -> EventRequest:
        return EventRequest(
            session_id=sid,
            subscriber_key=key,
            action=action,
            rating_group=400,
            context=RatingContext(timestamp=self.clock()),
            request_number=number,
        )

    def test_sms_uses_bundle_then_money_and_dedups(self) -> None:
        r = self.ocs.charge_event(self.event(RICH, EventAction.DIRECT_DEBITING))
        self.assertEqual((r.outcome, r.cost_micros), (Outcome.SUCCESS, 0))
        self.assertEqual(self.store.load(RICH).buckets["sms-100"].amount, 99)
        dup = self.ocs.charge_event(self.event(RICH, EventAction.DIRECT_DEBITING))
        self.assertTrue(dup.duplicate)
        self.assertEqual(self.store.load(RICH).buckets["sms-100"].amount, 99)
        paid = self.ocs.charge_event(self.event(SYNTH0, EventAction.DIRECT_DEBITING, sid="sms-2"))
        self.assertEqual(paid.cost_micros, 390_000)

    def test_balance_check_price_enquiry_and_refund(self) -> None:
        self.assertTrue(self.ocs.charge_event(self.event(SYNTH0, EventAction.CHECK_BALANCE)).enough_credit)
        self.assertFalse(
            self.ocs.charge_event(self.event(BROKE, EventAction.CHECK_BALANCE, sid="c2")).enough_credit
        )
        self.assertEqual(
            self.ocs.charge_event(self.event(BROKE, EventAction.PRICE_ENQUIRY, sid="p")).cost_micros, 390_000
        )
        self.ocs.charge_event(self.event(BROKE, EventAction.REFUND_ACCOUNT, sid="r"))
        self.assertEqual(self.store.load(BROKE).buckets["main"].amount, 390_000)

    def test_denied_and_limits(self) -> None:
        self.assertEqual(
            self.ocs.charge_event(self.event(SUSPENDED, EventAction.DIRECT_DEBITING)).outcome,
            Outcome.END_USER_SERVICE_DENIED,
        )
        self.assertEqual(
            self.ocs.charge_event(self.event(BROKE, EventAction.DIRECT_DEBITING, sid="b")).outcome,
            Outcome.CREDIT_LIMIT_REACHED,
        )


if __name__ == "__main__":
    unittest.main()
