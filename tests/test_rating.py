import copy
import unittest
from datetime import UTC, datetime, timedelta

from ocs.charging.models import RatingContext, UnitKind
from ocs.charging.rating import RatingEngine, RatingError, TariffPlan

from tests.helpers import CONFIG, MIB, MONDAY_PEAK, SATURDAY_OFFPEAK, load_plan


class RatingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = load_plan()
        self.rf = RatingEngine(self.plan)

    def rate(self, rg: int, at: datetime = MONDAY_PEAK, plmn: str | None = None):  # type: ignore[no-untyped-def]
        return self.rf.rate(rg, RatingContext(timestamp=at, serving_plmn=plmn))

    def test_voice_30_6_cadence(self) -> None:
        p = self.rate(300, SATURDAY_OFFPEAK)
        self.assertEqual(p.unit, UnitKind.SECONDS)
        self.assertEqual([p.billable_units(s) for s in (0, 1, 30, 31, 36, 37)], [0, 30, 30, 36, 36, 42])
        # 31 s -> 36 s billable at R$ 0.99/min = R$ 0.594
        self.assertEqual(p.cost(31), 594_000)

    def test_data_blocks_round_up_to_the_micro(self) -> None:
        p = self.rate(100)
        self.assertEqual(p.cost(MIB), 40_000)  # R$ 0.04 per MiB at home peak
        self.assertEqual(p.cost(1), 40)  # 1 KiB block = 39.0625 micros, rounded up
        self.assertEqual(p.cost(0), 0)

    def test_incremental_rating_applies_minimum_once(self) -> None:
        p = self.rate(300, SATURDAY_OFFPEAK)
        first = p.incremental_cost(0, 20)  # billed 30 s
        second = p.incremental_cost(20, 20)  # cumulative 40 s -> 42 s billed, +12 s
        self.assertEqual(first + second, p.cost(40))
        self.assertEqual(p.cost(40), p.cost(42))
        self.assertLess(first + second, 2 * p.cost(20))

    def test_max_units_for_budget_is_exact(self) -> None:
        p = self.rate(100)
        self.assertEqual(p.max_units_for(500_000, 50 * MIB), 12_800 * 1024)  # R$ 0.50 = 12.5 MiB
        self.assertEqual(p.max_units_for(0, 50 * MIB), 0)
        self.assertEqual(p.max_units_for(10**12, 5 * MIB), 5 * MIB)
        for budget in (1, 39, 40, 41, 12_345, 499_999):
            units = p.max_units_for(budget, 50 * MIB)
            self.assertLessEqual(p.cost(units), budget)
            self.assertGreater(p.cost(units + 1024), budget)

    def test_zones_by_serving_plmn(self) -> None:
        cases = {None: "home", "00101": "home", "72405": "national", "72201": "mercosul", "310260": "world"}
        for plmn, zone in cases.items():
            with self.subTest(plmn=plmn):
                self.assertEqual(self.rate(100, plmn=plmn).zone, zone)
        self.assertEqual(self.rate(100, plmn="310260").cost(MIB), 4_500_000)

    def test_time_bands(self) -> None:
        self.assertEqual(self.rate(100, MONDAY_PEAK).band, "peak")
        self.assertEqual(self.rate(100, SATURDAY_OFFPEAK).band, "offpeak")
        night = datetime(2026, 11, 30, 23, 30, tzinfo=UTC)  # 20:30 local
        self.assertEqual(self.rate(100, night).band, "offpeak")

    def test_valid_until_only_when_price_changes(self) -> None:
        before_switch = datetime(2026, 11, 30, 22, 59, tzinfo=UTC)  # 19:59 local, Monday
        data = self.rate(100, before_switch)
        self.assertEqual(data.valid_until, before_switch + timedelta(minutes=1))
        sms = self.rate(400, before_switch)  # same SMS price in both bands
        self.assertIsNone(sms.valid_until)

    def test_zero_rating(self) -> None:
        p = self.rate(999)
        self.assertTrue(p.zero_rated)
        self.assertEqual(p.cost(100 * MIB), 0)
        self.assertEqual(p.max_units_for(0, 7 * MIB), 7 * MIB)

    def test_unknown_rating_group(self) -> None:
        with self.assertRaises(RatingError):
            self.rate(12345)

    def test_plan_validation_rejects_missing_price(self) -> None:
        import tomllib

        doc = tomllib.loads((CONFIG / "tariffs.toml").read_text(encoding="utf-8"))
        broken = copy.deepcopy(doc)
        broken["services"][0]["prices"].pop("world/*")
        with self.assertRaises(ValueError):
            TariffPlan.from_dict(broken)
        dup = copy.deepcopy(doc)
        dup["services"][1]["rating_groups"] = [100]
        with self.assertRaises(ValueError):
            TariffPlan.from_dict(dup)


if __name__ == "__main__":
    unittest.main()
