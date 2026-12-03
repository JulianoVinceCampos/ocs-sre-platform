"""Rating Function (RF): turns (rating group, context, units) into money.

* Zone from the serving PLMN (home / national roaming / Mercosul / world).
* Time band (peak / off-peak) in the plan's local time zone.
* Charging increments (e.g. voice 30/6, data in 1 KiB blocks).
* Incremental rating: the session is charged ``cost(cumulative_after) - cost(cumulative_before)``,
  so minimum charges and rounding apply once per session, not once per CCR-U.
* ``valid_until``: next instant the price changes. The SBCF caps Validity-Time there (and
  sends Tariff-Time-Change) so usage is never rated with the wrong band.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, timezone, tzinfo
from decimal import ROUND_CEILING, Decimal, localcontext
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ocs.charging.models import MICROS_PER_UNIT, RatingContext, UnitKind

_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class RatingError(Exception):
    """No tariff applies (unknown rating group, missing price). Maps to DIAMETER_RATING_FAILED."""


@dataclass(frozen=True, slots=True)
class Zone:
    id: str
    plmns: frozenset[str]
    mccs: frozenset[str]
    default: bool = False

    def matches(self, plmn: str) -> bool:
        return plmn in self.plmns or plmn[:3] in self.mccs


@dataclass(frozen=True, slots=True)
class Band:
    id: str
    days: frozenset[int]
    start: time
    end: time
    default: bool = False

    def matches(self, local: datetime) -> bool:
        if self.default:
            return True
        return local.weekday() in self.days and self.start <= local.time() < self.end


@dataclass(frozen=True, slots=True)
class Service:
    id: str
    unit: UnitKind
    rating_groups: frozenset[int]
    service_contexts: tuple[str, ...]
    default_grant: int
    max_grant: int
    initial_increment: int
    increment: int
    price_unit: int
    prices: dict[str, Decimal]

    def price_for(self, zone: str, band: str) -> Decimal | None:
        for key in (f"{zone}/{band}", f"{zone}/*", f"*/{band}", "*/*"):
            if key in self.prices:
                return self.prices[key]
        return None


@dataclass(frozen=True, slots=True)
class Pricing:
    """Price of one rating group in one context. All money results are integer micros."""

    service: str
    unit: UnitKind
    rating_group: int
    zone: str
    band: str
    price: Decimal  # per `price_unit` service units
    price_unit: int
    initial_increment: int
    increment: int
    default_grant: int
    max_grant: int
    valid_until: datetime | None
    tariff_id: str

    @property
    def zero_rated(self) -> bool:
        return self.price == 0

    def billable_units(self, units: int) -> int:
        if units <= 0:
            return 0
        if units <= self.initial_increment:
            return self.initial_increment
        extra = units - self.initial_increment
        steps = -(-extra // self.increment)  # ceil division in integers
        return self.initial_increment + steps * self.increment

    def cost(self, units: int) -> int:
        """Total cost in micros for `units` of cumulative usage (rounded up, never floats)."""
        billable = self.billable_units(units)
        if billable == 0 or self.price == 0:
            return 0
        with localcontext() as ctx:
            ctx.prec = 40
            micros = Decimal(billable) * self.price * MICROS_PER_UNIT / self.price_unit
            return int(micros.to_integral_value(rounding=ROUND_CEILING))

    def incremental_cost(self, cumulative_before: int, additional: int) -> int:
        return self.cost(cumulative_before + additional) - self.cost(cumulative_before)

    def max_units_for(self, budget_micros: int, cap: int, cumulative_before: int = 0) -> int:
        """Largest u <= cap such that incremental_cost(cumulative_before, u) <= budget.

        Cost is monotonic non-decreasing in u, so a binary search is exact."""
        if cap <= 0:
            return 0
        if self.zero_rated or self.incremental_cost(cumulative_before, cap) <= budget_micros:
            return cap
        lo, hi = 0, cap  # invariant: cost(lo) <= budget < cost(hi)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.incremental_cost(cumulative_before, mid) <= budget_micros:
                lo = mid
            else:
                hi = mid
        return lo


def _load_tz(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        # Hosts without tzdata (e.g. distroless images): Brazil has no DST since 2019.
        if name == "America/Sao_Paulo":
            return timezone(timedelta(hours=-3), "BRT")
        raise


def _parse_time(value: str) -> time:
    hh, mm = value.split(":")
    return time(int(hh), int(mm))


class TariffPlan:
    def __init__(
        self,
        plan_id: str,
        currency: str,
        tz: tzinfo,
        home_plmn: str,
        zones: list[Zone],
        bands: list[Band],
        services: list[Service],
        quota_threshold_pct: int = 0,
    ) -> None:
        self.id = plan_id
        self.currency = currency
        self.tz = tz
        self.home_plmn = home_plmn
        self.zones = zones
        self.bands = bands
        self.services = services
        self.quota_threshold_pct = quota_threshold_pct
        self._by_rg: dict[int, Service] = {}
        for svc in services:
            for rg in svc.rating_groups:
                if rg in self._by_rg:
                    raise ValueError(f"rating group {rg} mapped twice ({self._by_rg[rg].id}, {svc.id})")
                self._by_rg[rg] = svc
        if not any(z.default for z in zones):
            raise ValueError("tariff plan needs a default zone")
        if not any(b.default for b in bands):
            raise ValueError("tariff plan needs a default band")
        self._validate_prices()

    def _validate_prices(self) -> None:
        """Fail at load time, not at 3 a.m. on the first roaming CCR."""
        for svc in self.services:
            for zone in self.zones:
                for band in self.bands:
                    if svc.price_for(zone.id, band.id) is None:
                        raise ValueError(f"service {svc.id}: no price for zone {zone.id} band {band.id}")

    @classmethod
    def from_toml(cls, path: str | Path) -> TariffPlan:
        with open(path, "rb") as fh:
            return cls.from_dict(tomllib.load(fh))

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> TariffPlan:
        plan = doc["plan"]
        zones = [
            Zone(
                id=z["id"],
                plmns=frozenset(z.get("plmns", [])),
                mccs=frozenset(z.get("mcc", [])),
                default=bool(z.get("default", False)),
            )
            for z in doc["zones"]
        ]
        bands = [
            Band(
                id=b["id"],
                days=frozenset(_DAYS[d] for d in b.get("days", [])),
                start=_parse_time(b.get("start", "00:00")),
                end=_parse_time(b.get("end", "00:00")),
                default=bool(b.get("default", False)),
            )
            for b in doc["bands"]
        ]
        services = []
        for s in doc["services"]:
            default_grant = int(s["default_grant"])
            services.append(
                Service(
                    id=s["id"],
                    unit=UnitKind(s["unit"]),
                    rating_groups=frozenset(int(rg) for rg in s["rating_groups"]),
                    service_contexts=tuple(s.get("service_contexts", [])),
                    default_grant=default_grant,
                    max_grant=int(s.get("max_grant", default_grant * 4)),
                    initial_increment=int(s.get("initial_increment", 1)),
                    increment=int(s.get("increment", 1)),
                    price_unit=int(s.get("price_unit", 1)),
                    prices={k: Decimal(str(v)) for k, v in s["prices"].items()},
                )
            )
        return cls(
            plan_id=plan["id"],
            currency=plan.get("currency", "BRL"),
            tz=_load_tz(plan.get("timezone", "UTC")),
            home_plmn=str(plan.get("home_plmn", "00101")),
            zones=zones,
            bands=bands,
            services=services,
            quota_threshold_pct=int(plan.get("quota_threshold_pct", 0)),
        )

    def service_for(self, rating_group: int) -> Service:
        svc = self._by_rg.get(rating_group)
        if svc is None:
            raise RatingError(f"no tariff for rating group {rating_group}")
        return svc

    def default_rating_group(self, service_context: str | None) -> int | None:
        for svc in self.services:
            if service_context in svc.service_contexts:
                return min(svc.rating_groups)
        return None

    def zone_for(self, plmn: str | None) -> Zone:
        plmn = plmn or self.home_plmn
        for zone in self.zones:
            if not zone.default and zone.matches(plmn):
                return zone
        return next(z for z in self.zones if z.default)

    def band_for(self, at: datetime) -> Band:
        local = at.astimezone(self.tz)
        for band in self.bands:
            if not band.default and band.matches(local):
                return band
        return next(b for b in self.bands if b.default)

    def next_band_change(self, at: datetime, horizon_days: int = 8) -> datetime | None:
        """First instant after `at` that falls in a different band, or None."""
        current = self.band_for(at)
        local = at.astimezone(self.tz)
        candidates: list[datetime] = []
        for day in range(horizon_days):
            date = (local + timedelta(days=day)).date()
            for band in self.bands:
                if band.default or date.weekday() not in band.days:
                    continue
                for t in (band.start, band.end):
                    candidates.append(datetime.combine(date, t, tzinfo=self.tz))
        for boundary in sorted(candidates):
            if boundary > at and self.band_for(boundary).id != current.id:
                return boundary.astimezone(UTC)
        return None


class RatingEngine:
    def __init__(self, plan: TariffPlan) -> None:
        self.plan = plan

    def rate(self, rating_group: int, ctx: RatingContext) -> Pricing:
        svc = self.plan.service_for(rating_group)
        zone = self.plan.zone_for(ctx.serving_plmn)
        band = self.plan.band_for(ctx.timestamp)
        price = svc.price_for(zone.id, band.id)
        if price is None:  # pragma: no cover - prevented by _validate_prices
            raise RatingError(f"no price for {svc.id} in {zone.id}/{band.id}")
        valid_until = None
        change = self.plan.next_band_change(ctx.timestamp)
        if change is not None:
            next_price = svc.price_for(zone.id, self.plan.band_for(change).id)
            if next_price != price:
                valid_until = change
        return Pricing(
            service=svc.id,
            unit=svc.unit,
            rating_group=rating_group,
            zone=zone.id,
            band=band.id,
            price=price,
            price_unit=svc.price_unit,
            initial_increment=svc.initial_increment,
            increment=svc.increment,
            default_grant=svc.default_grant,
            max_grant=svc.max_grant,
            valid_until=valid_until,
            tariff_id=f"{self.plan.id}:{svc.id}:{zone.id}:{band.id}",
        )
