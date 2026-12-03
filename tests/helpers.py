from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from ocs.charging.models import (
    ChargingObserver,
    ChargingRequest,
    RatingContext,
    RequestType,
    UnitKind,
    UnitRequest,
)
from ocs.charging.rating import TariffPlan
from ocs.charging.seed import provision_memory_store
from ocs.charging.system import OnlineChargingSystem
from ocs.store.memory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"

MONDAY_PEAK = datetime(2026, 11, 30, 13, 0, tzinfo=UTC)  # 10:00 in Sao Paulo, Monday
SATURDAY_OFFPEAK = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)  # 12:00 in Sao Paulo, Saturday
MIB = 1024 * 1024

RICH = "5511990000001"
POOR = "5511990000002"
SUSPENDED = "5511990000003"
BROKE = "5511990000004"
SYNTH0 = "5511991000000"


class MutableClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class RecordingObserver(ChargingObserver):
    def __init__(self) -> None:
        self.outcomes: list[str] = []
        self.charged: list[tuple[str, str, int, int, UnitKind]] = []
        self.overusage: list[tuple[str, int]] = []
        self.cdrs: list[str] = []
        self.duplicates = 0
        self.expired = 0

    def on_outcome(self, outcome: str) -> None:
        self.outcomes.append(outcome)

    def on_charge(self, service: str, zone: str, micros: int, units: int, unit: UnitKind) -> None:
        self.charged.append((service, zone, micros, units, unit))

    def on_overusage(self, service: str, units: int) -> None:
        self.overusage.append((service, units))

    def on_cdr(self, cause: str) -> None:
        self.cdrs.append(cause)

    def on_duplicate(self) -> None:
        self.duplicates += 1

    def on_expired(self, count: int) -> None:
        self.expired += count


def load_plan() -> TariffPlan:
    return TariffPlan.from_toml(CONFIG / "tariffs.toml")


def make_ocs(
    start: datetime = MONDAY_PEAK, data_dir: Path | None = None, synthetic: int = 5
) -> tuple[OnlineChargingSystem, InMemoryStore, MutableClock, RecordingObserver]:
    clock = MutableClock(start)
    store = InMemoryStore()
    provision_memory_store(store, clock(), CONFIG / "subscribers.toml", synthetic)
    observer = RecordingObserver()
    ocs = OnlineChargingSystem(
        load_plan(),
        store,
        node="ocs-test",
        data_dir=data_dir,
        clock=clock,
        validity_time=600,
        observer=observer,
    )
    return ocs, store, clock, observer


def ccr(
    session: str,
    subscriber: str,
    rtype: RequestType,
    number: int,
    units: list[UnitRequest],
    at: datetime,
    plmn: str | None = None,
) -> ChargingRequest:
    return ChargingRequest(
        session_id=session,
        subscriber_key=subscriber,
        request_type=rtype,
        request_number=number,
        units=units,
        context=RatingContext(timestamp=at, serving_plmn=plmn),
    )
